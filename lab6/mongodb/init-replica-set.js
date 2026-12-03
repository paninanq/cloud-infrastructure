// mongosh выполняет этот файл в одноразовом сервисе replica-init.
try {
  rs.status();
  print('Replica set уже инициализирован; данные и конфигурацию сохраняем.');
} catch (error) {
  if (error.code !== 94) { // NotYetInitialized
    throw error;
  }
  const result = rs.initiate({
    _id: 'rs0',
    members: [
      {_id: 0, host: 'mongo1:27017'},
      {_id: 1, host: 'mongo2:27017'},
      {_id: 2, host: 'mongo3:27017'},
    ],
  });
  if (result.ok !== 1) {
    throw new Error(JSON.stringify(result));
  }
}

let ready = false;
for (let attempt = 0; attempt < 120; attempt++) {
  const status = rs.status();
  const primary = status.members.filter(member => member.stateStr === 'PRIMARY');
  const secondaries = status.members.filter(member => member.stateStr === 'SECONDARY');
  if (primary.length === 1 && secondaries.length === 2) {
    printjson(status.members.map(member => ({name: member.name, state: member.stateStr})));
    ready = true;
    break;
  }
  sleep(1000);
}

if (!ready) {
  throw new Error('Не дождались одного PRIMARY и двух SECONDARY.');
}
