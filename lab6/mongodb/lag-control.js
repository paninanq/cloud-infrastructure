// Выполняется mongosh, подключённым к текущему PRIMARY через replica-set URI.
const action = process.env.LAG_ACTION;
const targetHost = 'mongo3:27017';
const delaySeconds = 30;
const config = rs.conf();
const target = config.members.find(member => member.host === targetHost);
if (!target) throw new Error(`В replica set нет ${targetHost}`);

const isNormal = target.priority === 1 && !target.hidden && Number(target.secondaryDelaySecs) === 0;
const isDelayed = target.priority === 0 && target.hidden && Number(target.secondaryDelaySecs) === delaySeconds;

if (action === 'enable' || action === 'disable') {
  // Этот опыт рассчитан на стандартную конфигурацию текущей лабы.
  // Чужие изменения не перезаписываем; исходные votes и остальные поля сохраняем.
  if (!isNormal && !isDelayed) {
    throw new Error('Неожиданные настройки mongo3. Ожидались обычный узел или настройки этого опыта.');
  }
  if (action === 'enable') {
    const state = rs.status().members.find(member => member.name === targetHost);
    if (state.stateStr !== 'SECONDARY' || state.health !== 1) {
      throw new Error('mongo3 должен быть здоровым SECONDARY. PRIMARY этим опытом не перенастраиваем.');
    }
  }
  const enable = action === 'enable';
  if ((enable && !isDelayed) || (!enable && !isNormal)) {
    target.priority = enable ? 0 : 1;
    target.hidden = enable;
    target.secondaryDelaySecs = enable ? delaySeconds : 0;
    const result = rs.reconfig(config);
    if (result.ok !== 1) throw new Error(JSON.stringify(result));
  }
  print(enable ? 'mongo3: задержка 30 с, hidden=true, priority=0.' : 'mongo3: задержка отключена, hidden=false, priority=1.');
} else if (action === 'status') {
  // Читаем собственные позиции узлов напрямую: без ожидания heartbeat-отчёта
  // о SECONDARY в статистике PRIMARY. Снимки всё равно не атомарны.
  const primaryStatus = db.adminCommand({replSetGetStatus: 1});
  const primarySelf = primaryStatus.members.find(member => member.self);
  const primaryCount = db.getSiblingDB('repair_requests').repair_requests.countDocuments({});
  const secondary = new Mongo(`mongodb://${targetHost}/admin?directConnection=true`);
  secondary.setReadPref('secondary');
  const secondaryStatus = secondary.getDB('admin').runCommand({replSetGetStatus: 1});
  const secondarySelf = secondaryStatus.members.find(member => member.self);
  const secondaryCount = secondary.getDB('repair_requests').repair_requests.countDocuments({});
  const primaryApplied = primaryStatus.optimes.lastAppliedWallTime;
  const secondaryApplied = secondaryStatus.optimes.lastAppliedWallTime;
  if (!(primaryApplied instanceof Date) || !(secondaryApplied instanceof Date)) {
    throw new Error('Не получены lastAppliedWallTime для обоих узлов.');
  }
  printjson({
    primary: {host: primarySelf.name, state: primarySelf.stateStr, applied: primaryApplied, requests: primaryCount},
    target: {
      host: targetHost, state: secondarySelf.stateStr, applied: secondaryApplied,
      requests: secondaryCount, configured_delay_seconds: Number(target.secondaryDelaySecs),
      hidden: target.hidden, priority: target.priority,
    },
    applied_time_gap_seconds: Math.max(0, (primaryApplied - secondaryApplied) / 1000),
    request_count_gap: primaryCount - secondaryCount,
  });
} else {
  throw new Error('LAG_ACTION: enable, status или disable');
}
