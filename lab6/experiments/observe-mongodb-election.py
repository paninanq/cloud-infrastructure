"""Probe HTTP reads/writes during a real MongoDB PRIMARY stop, then restore it.

Run on the host: python3 lab6/experiments/observe-mongodb-election.py
Only the container-side observer needs PyMongo (already installed in the app).
"""

import argparse
import concurrent.futures
import json
import queue
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICES = ('mongo1', 'mongo2', 'mongo3')
COMPOSE = ['docker', 'compose', '-f', str(ROOT / 'mongodb/compose.yaml')]


def utc():
    return datetime.now(timezone.utc).isoformat()


def summarize(evidence):
    events = evidence['events']
    http = [e for e in events if e['kind'] == 'http']
    new = next(e for e in events if e['kind'] == 'new_primary_observed')
    stop_at = datetime.fromisoformat(evidence['stop_started_at_utc'])
    new_at = datetime.fromisoformat(new['at_utc'])
    groups = {phase: {method: [] for method in ('GET', 'POST')}
              for phase in ('before_stop', 'stop_to_new_primary_observed', 'after_new_primary_observed')}
    for event in http:
        began = datetime.fromisoformat(event['started_at_utc'])
        phase = ('before_stop' if began < stop_at else
                 'stop_to_new_primary_observed' if began < new_at else 'after_new_primary_observed')
        groups[phase][event['method']].append(event)
    confirmed = {e['response']['last_record']['id'] for e in http
                 if e['method'] == 'POST' and e['status'] == 201}
    stored = {r['id'] for r in next(iter(evidence['restored']['records'].values()))}
    during = groups['stop_to_new_primary_observed']
    if not all(during[method] for method in ('GET', 'POST')) or not confirmed.issubset(stored):
        raise RuntimeError('Missing transition HTTP samples or a confirmed write; inspect evidence.')
    result = dict(
        old_primary=next(e['old_primary'] for e in events if e['kind'] == 'ready'),
        new_primary=new['primary'], stop_to_new_primary_observed_s=round((new_at-stop_at).total_seconds(), 6),
        no_primary_observed=any(e['kind'] == 'no_primary_observed' for e in events),
        total_requests=len(http), confirmed_writes=len(confirmed),
        all_confirmed_ids_present_on_all_members=all(
            confirmed.issubset({r['id'] for r in rows}) for rows in evidence['restored']['records'].values()),
        phases={},
    )
    for phase, methods in groups.items():
        result['phases'][phase] = {}
        for method, rows in methods.items():
            statuses = {}
            for row in rows:
                key = str(row['status'])
                statuses[key] = statuses.get(key, 0) + 1
            sources = sorted({(r.get('source') or r.get('response', {}).get('source') or {}).get('node', 'unknown')
                              for r in rows})
            result['phases'][phase][method] = dict(
                requests=len(rows), statuses=statuses, sources=sources,
                max_elapsed_ms=max((r['elapsed_ms'] for r in rows), default=None),
            )
    return result


def container_main(mode, run_id):
    from pymongo import MongoClient, ReadPreference

    clients = {
        node: MongoClient(
            f'mongodb://{node}:27017/?directConnection=true',
            serverSelectionTimeoutMS=350, connectTimeoutMS=350,
            socketTimeoutMS=350, heartbeatFrequencyMS=500,
        ) for node in SERVICES
    }
    origin = time.monotonic()
    output_lock = threading.Lock()

    def emit(kind, **fields):
        event = dict(kind=kind, at_utc=utc(), t_s=round(time.monotonic()-origin, 6), **fields)
        with output_lock:
            print(json.dumps(event, ensure_ascii=False), flush=True)
        return event

    def hello(node):
        began = time.monotonic()-origin
        try:
            info = clients[node].admin.command('hello', read_preference=ReadPreference.NEAREST)
            return dict(node=node, started_s=round(began, 6), completed_s=round(time.monotonic()-origin, 6),
                        writable=bool(info.get('isWritablePrimary')), secondary=bool(info.get('secondary')),
                        primary=info.get('primary'))
        except Exception as error:
            return dict(node=node, started_s=round(began, 6), completed_s=round(time.monotonic()-origin, 6),
                        error=type(error).__name__)

    def snapshot():
        result = dict(at_utc=utc(), members=[], config=[], records={})
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            result['members'] = list(pool.map(hello, SERVICES))
        primary = next((r['node'] for r in result['members'] if r.get('writable')), None)
        if primary:
            cfg = clients[primary].admin.command('replSetGetConfig')['config']
            result['config'] = [dict(node=m['host'].split(':')[0], delay=m.get('secondaryDelaySecs', 0),
                                     hidden=m.get('hidden', False), priority=m.get('priority', 1))
                                for m in cfg['members']]
        if run_id:
            for node, client in clients.items():
                rows = client.repair_requests.get_collection(
                    'repair_requests', read_preference=ReadPreference.NEAREST,
                ).find({'issue': {'$regex': '^'+run_id+':'}})
                result['records'][node] = sorted(
                    [dict(id=str(row['_id']), marker=row['issue']) for row in rows], key=lambda r:r['marker'],
                )
        return result

    if mode == 'snapshot':
        print(json.dumps(snapshot(), ensure_ascii=False), flush=True)
        return

    initial = snapshot()
    old = next(r['node'] for r in initial['members'] if r.get('writable'))
    emit('ready', run_id=run_id, old_primary=old, initial=initial, origin_utc=utc())
    finished = threading.Event()
    counter_lock = threading.Lock()
    counter = 0

    def request(method, purpose):
        nonlocal counter
        marker = None
        data = None
        if method == 'POST':
            with counter_lock:
                counter += 1
                marker = f'{run_id}:write-{counter:04d}'
            data = json.dumps(dict(car_model='Lada Vesta', issue=marker)).encode()
        started = time.monotonic()-origin
        started_utc = utc()
        req = urllib.request.Request('http://127.0.0.1:8080/api/requests', data=data, method=method,
                                     headers={'Content-Type':'application/json'})
        status = None
        body = {}
        transport_error = None
        try:
            with urllib.request.urlopen(req, timeout=15) as response:
                status = response.status
                body = json.load(response)
        except urllib.error.HTTPError as error:
            status = error.code
            body = json.load(error)
        except Exception as error:
            transport_error = f'{type(error).__name__}: {error}'
        completed = time.monotonic()-origin
        fields = dict(method=method, purpose=purpose, started_at_utc=started_utc,
                      started_s=round(started, 6), completed_s=round(completed, 6),
                      elapsed_ms=round((completed-started)*1000, 3), status=status, marker=marker)
        if method == 'GET' and status == 200:
            records = body['records']
            fields.update(source=body.get('source'), shown=len(records),
                          visible_probe_ids=[r['id'] for r in records if r['issue'].startswith(run_id+':')])
        else:
            fields['response'] = body
        if transport_error:
            fields['transport_error'] = transport_error
        return emit('http', **fields)

    def loop(method):
        while not finished.is_set():
            request(method, 'continuous')
            finished.wait(0.15)

    workers = [threading.Thread(target=loop, args=(method,)) for method in ('GET','POST')]
    for thread in workers:
        thread.start()
    targeted = []
    no_primary_seen = False
    new_primary_at = None
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            while time.monotonic()-origin < 45:
                began = time.monotonic()-origin
                members = list(pool.map(hello, SERVICES))
                writable = [r['node'] for r in members if r.get('writable')]
                event = emit('topology', started_s=round(began, 6), members=members, writable=writable)
                if not writable and not no_primary_seen:
                    no_primary_seen = True
                    emit('no_primary_observed')
                    # Independent requests start immediately after this direct observation.
                    for method in ('GET','POST'):
                        thread = threading.Thread(target=request, args=(method, 'no_primary_observed'))
                        thread.start()
                        targeted.append(thread)
                if writable and old not in writable and new_primary_at is None:
                    new_primary_at = event['t_s']
                    emit('new_primary_observed', primary=writable[0])
                if new_primary_at is not None and time.monotonic()-origin >= max(12, new_primary_at+6):
                    break
                finished.wait(0.1)
    finally:
        finished.set()
        for thread in workers+targeted:
            thread.join(timeout=17)
        for client in clients.values():
            client.close()
        emit('probe_finished', no_primary_seen=no_primary_seen)


def host_main(check_only):
    source = Path(__file__).read_text()
    run_id = 'lab6-election-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'-'+uuid.uuid4().hex[:6]

    def command(mode, marker=''):
        return [*COMPOSE, 'exec', '-T', 'app', 'python', '-u', '-', '--container', mode, '--run-id', marker]

    def snapshot(marker=''):
        process = subprocess.run(command('snapshot', marker), input=source, text=True,
                                 capture_output=True, timeout=20, check=True)
        return json.loads(process.stdout)

    def healthy(state):
        members=state['members']
        return (len(members)==3 and sum(bool(r.get('writable')) for r in members)==1
                and sum(bool(r.get('secondary')) for r in members)==2
                and all('error' not in r for r in members))

    initial=snapshot()
    if not healthy(initial) or any(c['delay'] or c['hidden'] or c['priority']!=1 for c in initial['config']):
        raise RuntimeError('Need three healthy ordinary members before the experiment.')
    old=next(r['node'] for r in initial['members'] if r.get('writable'))
    print(json.dumps(dict(preflight='ok', old_primary=old, run_id=run_id)), flush=True)
    if check_only:
        return

    evidence=dict(run_id=run_id, initial=initial, events=[], measurement_notes=[
        'HTTP and direct topology samples share a monotonic clock inside the app container.',
        'Direct hello observations of different nodes are concurrent but not atomic; absence means no writable primary was observed.',
        'Stop-to-observation includes command execution, graceful stop or force termination, and polling overhead.',
        'No retries of failed HTTP writes; unique issue markers permit checking ambiguous operations.',
    ])
    output=ROOT/'evidence/mongodb-election-http.json'
    events_queue=queue.Queue()
    errors=[]
    probe=None
    stop_attempted=False
    try:
        probe=subprocess.Popen(command('probe',run_id), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True)
        def collect():
            for line in probe.stdout:
                try:
                    event=json.loads(line)
                    evidence['events'].append(event)
                    events_queue.put(event)
                except json.JSONDecodeError:
                    errors.append(line)
        def collect_errors():
            errors.append(probe.stderr.read())
        collector=threading.Thread(target=collect)
        stderr_collector=threading.Thread(target=collect_errors)
        collector.start(); stderr_collector.start()
        probe.stdin.write(source); probe.stdin.close()
        while events_queue.get(timeout=20)['kind']!='ready':
            pass
        time.sleep(3)  # Baseline traffic is already running; stop exactly one primary.
        evidence['stop_started_at_utc']=utc()
        started=time.monotonic()
        stop_attempted=True
        print(f'Stopping {old}; HTTP probes and direct hello sampling continue.', flush=True)
        stop=subprocess.run([*COMPOSE,'stop',old], text=True,capture_output=True,timeout=35)
        evidence['stop_result']=dict(returncode=stop.returncode,stdout=stop.stdout,stderr=stop.stderr,
                                     duration_s=round(time.monotonic()-started,6),completed_at_utc=utc())
        stop.check_returncode()
        probe.wait(timeout=55)
        collector.join(timeout=5); stderr_collector.join(timeout=5)
        evidence['probe_exit_code']=probe.returncode
        if probe.returncode!=0:
            raise RuntimeError('Observer failed: '+''.join(errors))
        print('HTTP observation completed; restoring the stopped node.', flush=True)
    except BaseException as error:
        evidence['experiment_error']=f'{type(error).__name__}: {error}'
        raise
    finally:
        if probe is not None and probe.poll() is None:
            probe.terminate()
            probe.wait(timeout=5)
        if stop_attempted:
            restore=subprocess.run([*COMPOSE,'start',old],capture_output=True,text=True,timeout=30)
            evidence['restore_result']=dict(returncode=restore.returncode,stdout=restore.stdout,stderr=restore.stderr)
            deadline=time.monotonic()+70
            while restore.returncode==0 and time.monotonic()<deadline:
                try:
                    final=snapshot(run_id)
                    record_sets=[{r['id'] for r in rows} for rows in final['records'].values()]
                    if healthy(final) and len(record_sets)==3 and all(s==record_sets[0] for s in record_sets):
                        evidence['restored']=final
                        break
                except (subprocess.SubprocessError,json.JSONDecodeError):
                    pass
                time.sleep(1)
        evidence['observer_stderr']=''.join(errors)
        evidence['completed_at_utc']=utc()
        output.parent.mkdir(exist_ok=True)
        output.write_text(json.dumps(evidence,ensure_ascii=False,indent=2)+'\n')
    if 'restored' not in evidence:
        raise RuntimeError('Restoration not verified; inspect evidence and containers.')
    # A fast, coordinated transition may never produce a sampled no-primary state.
    # The required evidence is actual HTTP traffic in the transition window.
    evidence['summary'] = summarize(evidence)
    output.write_text(json.dumps(evidence, ensure_ascii=False, indent=2)+'\n')
    print(json.dumps(evidence['summary'], ensure_ascii=False), flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check',action='store_true',help='read-only preflight, without writes or stop')
    parser.add_argument('--summarize-existing',type=Path,
                        help='summarize an existing JSON without any database or Docker action')
    parser.add_argument('--container',choices=('snapshot','probe'),help=argparse.SUPPRESS)
    parser.add_argument('--run-id',default='',help=argparse.SUPPRESS)
    args=parser.parse_args()
    if args.summarize_existing:
        evidence=json.loads(args.summarize_existing.read_text())
        evidence['summary']=summarize(evidence)
        args.summarize_existing.write_text(json.dumps(evidence,ensure_ascii=False,indent=2)+'\n')
        print(json.dumps(evidence['summary'],ensure_ascii=False,indent=2))
    elif args.container:
        container_main(args.container,args.run_id)
    else:
        host_main(args.check)
