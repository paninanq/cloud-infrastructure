"""Учебный HTTP-сервис: запись в primary, чтение только с реплики."""

import logging
import os
import random
import threading
from datetime import datetime, timezone
from time import perf_counter

import psycopg
from flask import Flask, abort, jsonify, render_template, request
from psycopg.rows import dict_row
from pymongo import MongoClient, ReadPreference, monitoring
from pymongo.errors import PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern
from werkzeug.exceptions import HTTPException


logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
CARS = ["Lada Vesta", "Toyota Camry", "Kia Rio", "Geely Coolray"]
ISSUES = ["Замена масла", "Диагностика тормозов", "Стук в подвеске", "Замена аккумулятора"]
LIST_LIMIT = 100
MAX_LOAD = 10000


def serialize_record(record):
    record = dict(record)
    record["id"] = str(record.pop("_id") if "_id" in record else record["id"])
    created_at = record["created_at"]
    record["created_at"] = created_at.astimezone(timezone.utc).isoformat()
    return record


class PostgresStore:
    name = "PostgreSQL"
    read_policy = "Адрес чтения настроен отдельно; фактическая роль узла показана ниже"
    write_policy = "Запись в настроенный primary"

    def __init__(self):
        self.primary_dsn = os.environ["PRIMARY_DSN"]
        self.replica_dsn = os.environ["REPLICA_DSN"]

    def connect(self, dsn):
        return psycopg.connect(
            dsn, autocommit=True, row_factory=dict_row,
            connect_timeout=3, options="-c statement_timeout=5000",
        )

    @staticmethod
    def source(connection):
        info = connection.execute(
            "SELECT inet_server_addr()::text AS address, "
            "inet_server_port() AS port, pg_is_in_recovery() AS in_recovery"
        ).fetchone()
        return {
            "node": f"{connection.info.host}:{info['port']} ({info['address']})",
            "role": "STANDBY" if info["in_recovery"] else "PRIMARY",
        }

    def create_many(self, count, car_model, issue, progress):
        # Каждый INSERT — отдельный COMMIT, чтобы реплика могла догонять поток.
        with self.connect(self.primary_dsn) as connection:
            source = self.source(connection)
            for _ in range(count):
                record = connection.execute(
                    "INSERT INTO repair_requests (car_model, issue) "
                    "VALUES (%s, %s) RETURNING id, car_model, issue, created_at",
                    (car_model or random.choice(CARS), issue or random.choice(ISSUES)),
                ).fetchone()
                progress["confirmed"] += 1
                progress["last_record"] = serialize_record(record)
            return source

    def list_records(self):
        # При недоступности standby на primary не переключаемся.
        with self.connect(self.replica_dsn) as connection:
            with connection.transaction():
                connection.execute("SET TRANSACTION READ ONLY")
                source = self.source(connection)
                rows = connection.execute(
                    "SELECT id, car_model, issue, created_at FROM repair_requests "
                    "ORDER BY id DESC LIMIT %s", (LIST_LIMIT,),
                ).fetchall()
        return [serialize_record(row) for row in rows], source


class CommandSource(monitoring.CommandListener):
    """Адрес реально обслужившего операцию узла, отдельно для каждого потока."""

    def __init__(self):
        self.local = threading.local()

    def started(self, event):
        pass

    def succeeded(self, event):
        if event.command_name in {"insert", "find", "getMore"}:
            host, port = event.connection_id
            self.local.node = f"{host}:{port}"

    def failed(self, event):
        pass

    def reset(self):
        self.local.node = None

    def node(self):
        return self.local.node


class MongoStore:
    name = "MongoDB"
    read_policy = "read preference: secondary · read concern: local"
    write_policy = "Текущий PRIMARY · write concern: w=1"

    def __init__(self):
        self.observer = CommandSource()
        options = {
            "serverSelectionTimeoutMS": 5000,
            "connectTimeoutMS": 3000,
            "socketTimeoutMS": 5000,
            "retryWrites": False,
            "tz_aware": True,
            "event_listeners": [self.observer],
        }
        # Клиенты живут всё время работы процесса и отслеживают изменения топологии.
        self.writer = MongoClient(
            os.environ["MONGO_PRIMARY_URI"], read_preference=ReadPreference.PRIMARY,
            **options,
        )
        self.reader = MongoClient(
            os.environ["MONGO_REPLICA_URI"], read_preference=ReadPreference.SECONDARY,
            **options,
        )
        database = os.getenv("MONGO_DATABASE", "repair_requests")
        self.writes = self.writer[database].get_collection(
            "repair_requests", write_concern=WriteConcern(w=1),
        )
        self.reads = self.reader[database].get_collection(
            "repair_requests", read_preference=ReadPreference.SECONDARY,
            read_concern=ReadConcern("local"),
        )

    def create_many(self, count, car_model, issue, progress):
        self.observer.reset()
        for _ in range(count):
            record = {
                "car_model": car_model or random.choice(CARS),
                "issue": issue or random.choice(ISSUES),
                "created_at": datetime.now(timezone.utc),
            }
            # Отдельные записи позволяют наблюдать репликацию во время нагрузки.
            self.writes.insert_one(record)
            progress["confirmed"] += 1
            progress["last_record"] = serialize_record(record)
        return {"node": self.observer.node(), "role": "PRIMARY"}

    def list_records(self):
        self.observer.reset()
        rows = list(self.reads.find({}).sort([("created_at", -1), ("_id", -1)]).limit(LIST_LIMIT))
        # Строго SECONDARY: если secondary нет, получаем ошибку, а не чтение primary.
        return [serialize_record(row) for row in rows], {
            "node": self.observer.node(), "role": "SECONDARY",
        }


def create_app():
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 16 * 1024
    app.json.ensure_ascii = False
    backend = os.getenv("DB_BACKEND", "postgresql")
    if backend not in {"postgresql", "mongodb"}:
        raise ValueError("DB_BACKEND должен быть postgresql или mongodb")
    store = PostgresStore() if backend == "postgresql" else MongoStore()

    @app.after_request
    def no_cache(response):
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(HTTPException)
    def http_error(error):
        response = error.get_response()
        response.data = app.json.dumps({"error": error.description})
        response.content_type = "application/json"
        return response

    @app.errorhandler(psycopg.Error)
    @app.errorhandler(PyMongoError)
    def database_error(error):
        logger.exception("Ошибка обращения к БД")
        return jsonify(error=f"База недоступна или отклонила запрос ({type(error).__name__})."), 503

    @app.get("/")
    def index():
        return render_template(
            "index.html", backend=store.name,
            read_policy=store.read_policy, write_policy=store.write_policy,
        )

    @app.get("/healthz")
    def health():
        # Проверяем процесс HTTP, а не доступность БД: отказы видны в интерфейсе.
        return {"status": "ok", "backend": backend}

    @app.get("/api/requests")
    def list_records():
        started = perf_counter()
        records, source = store.list_records()
        return {
            "records": records, "source": source, "limit": LIST_LIMIT,
            "elapsed_ms": round((perf_counter() - started) * 1000, 1),
        }

    def write_records(is_load):
        payload = request.get_json()
        if not isinstance(payload, dict):
            abort(400, description="Тело запроса должно быть JSON-объектом.")
        count = payload.get("count", 1000) if is_load else 1
        if type(count) is not int or not 1 <= count <= MAX_LOAD:
            abort(400, description=f"Количество должно быть целым числом от 1 до {MAX_LOAD}.")
        fields = {}
        for key, limit in (("car_model", 100), ("issue", 500)):
            value = payload.get(key, "")
            if not isinstance(value, str) or len(value) > limit:
                abort(400, description=f"Поле {key} должно быть строкой не длиннее {limit} символов.")
            fields[key] = value.strip()
        progress = {"confirmed": 0, "last_record": None}
        started = perf_counter()
        try:
            source = store.create_many(count, **fields, progress=progress)
        except (psycopg.Error, PyMongoError) as error:
            logger.exception("Запись прервалась после %s подтверждений", progress["confirmed"])
            return jsonify(
                **progress,
                error=f"Запись прервалась ({type(error).__name__}). "
                      "Неподтверждённая операция могла успеть выполниться; не повторяйте пакет вслепую.",
            ), 503
        return jsonify(
            **progress, source=source,
            elapsed_ms=round((perf_counter() - started) * 1000, 1),
        ), 201

    @app.post("/api/requests")
    def create_record():
        return write_records(is_load=False)

    @app.post("/api/load")
    def load():
        return write_records(is_load=True)

    return app


if __name__ == "__main__":
    create_app().run(host="0.0.0.0", port=8080, threaded=True, use_reloader=False)
