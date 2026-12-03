// Подключение через replica-set URI автоматически найдёт текущий primary.
const database = db.getSiblingDB('repair_requests');
const recordId = new ObjectId();
const result = database.repair_requests.insertOne({
  _id: recordId,
  car_model: 'Lada Vesta',
  issue: 'Проверка репликации',
  created_at: new Date(),
}, {writeConcern: {w: 'majority', wtimeout: 10000}});
if (!result.acknowledged) {
  throw new Error('Запись не подтверждена.');
}
print(`В primary создана заявка _id=${recordId}`);

const secondaries = rs.status().members.filter(member => member.stateStr === 'SECONDARY');
if (secondaries.length !== 2) {
  throw new Error('Для этой проверки нужны два SECONDARY.');
}
for (const member of secondaries) {
  // directConnection исключает перенаправление чтения на другой узел.
  const connection = new Mongo(`mongodb://${member.name}/?directConnection=true`);
  connection.setReadPref('secondary');
  const collection = connection.getDB('repair_requests').repair_requests;
  let record = null;
  for (let attempt = 0; attempt < 30; attempt++) {
    record = collection.findOne({_id: recordId});
    if (record !== null) break;
    sleep(1000);
  }
  if (record === null) {
    throw new Error(`Заявка не появилась на ${member.name} за 30 проверок.`);
  }
  print(`Заявка прочитана с ${member.name}:`);
  printjson(record);
}
