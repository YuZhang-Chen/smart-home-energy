import { ServerNode, Endpoint } from '@matter/main';
import { AggregatorEndpoint } from '@matter/main/endpoints/aggregator';
import { LaundryWasherDevice } from '@matter/main/devices/laundry-washer';
import { RoomAirConditionerDevice } from '@matter/main/devices/room-air-conditioner';
import { ColorTemperatureLightDevice } from '@matter/main/devices/color-temperature-light';
import { WindowCoveringDevice } from '@matter/main/devices/window-covering';
import { BasicVideoPlayerDevice } from '@matter/main/devices/basic-video-player';
import { BridgedDeviceBasicInformationServer } from '@matter/main/behaviors/bridged-device-basic-information';
import { OperationalStateServer } from '@matter/main/behaviors/operational-state';
import { OnOffServer } from '@matter/main/behaviors/on-off';
import { ThermostatServer } from '@matter/main/behaviors/thermostat';
import { LevelControlServer } from '@matter/main/behaviors/level-control';
import { ColorControlServer } from '@matter/main/behaviors/color-control';
import { WindowCoveringServer } from '@matter/main/behaviors/window-covering';
import { MediaPlaybackServer } from '@matter/main/behaviors/media-playback';
import { MediaInputServer } from '@matter/main/behaviors/media-input';
import { hasLocalActor } from '@matter/protocol';
import { inflateRawSync } from 'node:zlib';
import { mkdirSync, existsSync, readFileSync, writeFileSync, renameSync } from 'node:fs';
import { join } from 'node:path';
import { isDeepStrictEqual } from 'node:util';
import mqtt from 'mqtt';
import { HemsBase, root, emit, port, passcode, discriminator, basicInformation } from './common.mjs';

mkdirSync(root, { recursive: true });
const journalPath = join(root, 'bridge-commands.json');
const journal = existsSync(journalPath) ? JSON.parse(readFileSync(journalPath, 'utf8')) : {};
const saveJournal = () => { writeFileSync(journalPath + '.tmp', JSON.stringify(journal)); renameSync(journalPath + '.tmp', journalPath); };
const prefix = (process.env.HEMS_MQTT_ROOT || 'home/hems').replace(/\/$/, '');
const mqttClient = mqtt.connect({ host: process.env.MQTT_HOST || '127.0.0.1', port: Number(process.env.MQTT_PORT || 1883),
  reconnectPeriod: 1000, clean: true, queueQoSZero: false });
const endpoints = new Map(), contexts = new Map(), chunks = new Map(), pending = new Map(), snapshots = new Map();
const deviceFor = endpoint => endpoint.id;
const STATE_VERSIONED_DEVICES = new Set(['bulb-1', 'curtain-1', 'tv-1']);
const TV_INPUTS = ['HDMI1', 'HDMI2', 'HDMI3', 'HDMI4'];
const TV_PLAYBACK_TO_STATE = { playing: 0, paused: 1, stopped: 2 };
const percentToLift100ths = percent => Math.max(0, Math.min(10000, Math.round((100 - Number(percent)) * 100)));
const volumeToLevel = volume => Math.max(0, Math.min(254, Math.round(Number(volume) * 254 / 100)));

class HemsServer extends HemsBase {
  prepare({ id, index, count, chunk }) {
    const device = deviceFor(this.endpoint);
    if (!count || count > 256 || index >= count || chunk.length > 600) throw new Error('Invalid context chunk');
    let transfer = chunks.get(device);
    if (!transfer || transfer.id !== id || transfer.count !== count || index === 0) {
      transfer = { id, count, parts: Array(count), at: Date.now() };
      chunks.set(device, transfer);
    }
    if (Date.now() - transfer.at > 5000) throw new Error('Context transfer expired');
    transfer.parts[index] = chunk;
    if (transfer.parts.filter(part => part !== undefined).length === count) {
      const command = JSON.parse(inflateRawSync(Buffer.from(transfer.parts.join(''), 'base64'), { maxOutputLength: 65536 }).toString('utf8'));
      if (command.command_id !== id || command.device_id !== device || Date.parse(command.expires_at) <= Date.now()) throw new Error('Invalid/expired execution context');
      if (!['query', 'reset', 'start', 'stop', 'set'].includes(command.action)) throw new Error('Invalid device action');
      if (device === 'bulb-1' && command.action === 'set' && (command.protocol_version !== 2 ||
          !command.authorization_ref?.startsWith('request:') || command.expected_state_version < 0 ||
          (command.level !== null && (!Number.isInteger(command.level) || command.level < 1 || command.level > 254)) ||
          (command.mired !== null && (!Number.isInteger(command.mired) || command.mired < 154 || command.mired > 370)))) throw new Error('Invalid bulb context');
      if (device === 'curtain-1' && ['set', 'stop'].includes(command.action) && (command.protocol_version !== 2 ||
          !command.authorization_ref?.startsWith('request:') || command.expected_state_version < 0 ||
          (command.action === 'set' && (typeof command.target_position !== 'number' || command.target_position < 0 || command.target_position > 100)))) throw new Error('Invalid curtain context');
      if (device === 'tv-1' && command.action === 'set' && (command.protocol_version !== 2 ||
          !command.authorization_ref?.startsWith('request:') || command.expected_state_version < 0 ||
          (command.volume !== null && (!Number.isInteger(command.volume) || command.volume < 0 || command.volume > 100)) ||
          (command.input !== null && !TV_INPUTS.includes(command.input)) ||
          (command.playback !== null && !(command.playback in TV_PLAYBACK_TO_STATE)))) throw new Error('Invalid TV context');
      if (command.action === 'start' && (!command.plan || !command.approval || !command.task_id || !command.run_id || command.plan_version < 1)) throw new Error('Missing approval');
      const previous = journal[id];
      if (previous && !isDeepStrictEqual(previous.command, command)) throw new Error('Command ID reused with different context');
      contexts.set(device, command);
      chunks.delete(device);
      if (!previous) {
        journal[id] = { command, prepared: true };
        saveJournal();
      }
    }
  }
  async auxiliary() {
    const device = deviceFor(this.endpoint), action = contexts.get(device)?.action;
    if (!['query', 'reset'].includes(action)) throw new Error('Auxiliary action requires fresh context');
    const result = await execute(device, action);
    this.state.result = JSON.stringify(result);
  }
}

async function execute(device, action) {
  const command = contexts.get(device);
  if (!command || command.action !== action || Date.parse(command.expires_at) <= Date.now()) throw new Error('No matching fresh approval context');
  if (!mqttClient.connected) throw new Error('MQTT device link offline');
  const previous = journal[command.command_id];
  if (previous?.result) {
    if (!previous.result.accepted) throw new Error(previous.result.message);
    return previous.result;
  }
  const snapshot = snapshots.get(device);
  if (!snapshot || Date.now() - Date.parse(snapshot.observed_at) > 10000 || snapshot.boot_id !== command.expected_boot ||
      (STATE_VERSIONED_DEVICES.has(device) ? snapshot.state_version !== command.expected_state_version : snapshot.clock_id !== command.clock_id)) throw new Error('Device state is stale or identity changed');
  // Device also persists deduplication. No retry with a different command ID.
  const result = await new Promise((resolve, reject) => {
    const timeout = setTimeout(() => { pending.delete(command.command_id); reject(new Error('MQTT confirmation timeout')); }, 4000);
    pending.set(command.command_id, value => { clearTimeout(timeout); resolve(value); });
    mqttClient.publish(`${prefix}/devices/${device}/command`, JSON.stringify(command), { qos: 1, retain: false }, error => {
      if (error) { clearTimeout(timeout); pending.delete(command.command_id); reject(error); }
    });
  });
  journal[command.command_id] = { command, result };
  saveJournal();
  if (!result.accepted) throw new Error(result.message);
  return result;
}

class WasherOperations extends OperationalStateServer {
  async start() { this.agent.get(HemsServer).state.result = JSON.stringify(await execute(deviceFor(this.endpoint), 'start')); return { commandResponseState: { errorStateId: 0 } }; }
  async stop() { this.agent.get(HemsServer).state.result = JSON.stringify(await execute(deviceFor(this.endpoint), 'stop')); return { commandResponseState: { errorStateId: 0 } }; }
  async pause() { throw new Error('Pause is not authorized by this teaching program'); }
  async resume() { throw new Error('Resume is not supported'); }
}
class ACOnOff extends OnOffServer {
  async on() { this.agent.get(HemsServer).state.result = JSON.stringify(await execute(deviceFor(this.endpoint), 'start')); }
  async off() { this.agent.get(HemsServer).state.result = JSON.stringify(await execute(deviceFor(this.endpoint), 'stop')); }
  async toggle() { throw new Error('Explicit approved action required'); }
}
class ACThermostat extends ThermostatServer.with('Cooling') {
  async initialize() {
    await super.initialize();
    this.reactTo(this.events.occupiedCoolingSetpoint$Changing, value => {
      if (hasLocalActor(this.context)) return;
      const c = contexts.get(deviceFor(this.endpoint));
      if (value !== this.state.occupiedCoolingSetpoint && (!c?.plan || c.action !== 'start' || Date.parse(c.expires_at) <= Date.now() || value !== Math.round(c.plan.constraints.target_c * 100))) throw new Error('Setpoint outside prepared plan');
    });
  }
}
function bulbContext(expectedField, expectedValue) {
  const command = contexts.get('bulb-1');
  if (!command || command.action !== 'set' || command[expectedField] !== expectedValue) throw new Error('Bulb operation outside prepared target');
  return command;
}
async function bulbExecute(expectedField, expectedValue) {
  bulbContext(expectedField, expectedValue);
  return execute('bulb-1', 'set');
}
class BulbOnOff extends OnOffServer.with('Lighting') {
  async on() { this.agent.get(HemsServer).state.result = JSON.stringify(await bulbExecute('power', true)); }
  async off() { this.agent.get(HemsServer).state.result = JSON.stringify(await bulbExecute('power', false)); }
  async toggle() { throw new Error('Explicit bulb target required'); }
}
class BulbLevel extends LevelControlServer.with('OnOff', 'Lighting') {
  async moveToLevelWithOnOff({ level }) { this.agent.get(HemsServer).state.result = JSON.stringify(await bulbExecute('level', level)); }
  async moveToLevel({ level }) { this.agent.get(HemsServer).state.result = JSON.stringify(await bulbExecute('level', level)); }
}
class BulbColor extends ColorControlServer.with('ColorTemperature') {
  async moveToColorTemperature({ colorTemperatureMireds }) {
    const command = bulbContext('mired', colorTemperatureMireds);
    if (command.level === null && command.power === null)
      this.agent.get(HemsServer).state.result = JSON.stringify(await execute('bulb-1', 'set'));
  }
}

class CurtainCovering extends WindowCoveringServer.with('Lift', 'PositionAwareLift') {
  async goToLiftPercentage({ liftPercent100thsValue }) {
    const command = contexts.get('curtain-1');
    if (!command || command.action !== 'set' || percentToLift100ths(command.target_position) !== liftPercent100thsValue) {
      throw new Error('Curtain operation outside prepared target');
    }
    this.agent.get(HemsServer).state.result = JSON.stringify(await execute('curtain-1', 'set'));
  }
  async stopMotion() {
    const command = contexts.get('curtain-1');
    if (!command || command.action !== 'stop') throw new Error('Curtain stop outside prepared target');
    this.agent.get(HemsServer).state.result = JSON.stringify(await execute('curtain-1', 'stop'));
  }
}

function tvCommandOrThrow() {
  const command = contexts.get('tv-1');
  if (!command || command.action !== 'set') throw new Error('TV operation outside prepared target');
  return command;
}
function isTvFinalStep(command, step) {
  const order = [];
  if (command.input !== null) order.push('input');
  if (command.volume !== null) order.push('volume');
  if (command.playback !== null) order.push('playback');
  if (command.power !== null) order.push('power');
  if (!order.length && command.muted !== null) order.push('muted');
  return order.at(-1) === step;
}
class TVOnOff extends OnOffServer {
  async on() {
    const command = tvCommandOrThrow();
    if (command.power !== true) throw new Error('TV on outside prepared target');
    this.agent.get(HemsServer).state.result = JSON.stringify(await execute('tv-1', 'set'));
  }
  async off() {
    const command = tvCommandOrThrow();
    if (command.power !== false) throw new Error('TV off outside prepared target');
    this.agent.get(HemsServer).state.result = JSON.stringify(await execute('tv-1', 'set'));
  }
  async toggle() { throw new Error('Explicit TV target required'); }
}
class TVLevel extends LevelControlServer {
  async moveToLevel({ level }) {
    const command = tvCommandOrThrow();
    const expected = command.volume !== null ? volumeToLevel(command.volume) : null;
    if (expected !== null && expected !== level) throw new Error('TV level outside prepared target');
    if (isTvFinalStep(command, 'volume') || (command.volume === null && isTvFinalStep(command, 'muted'))) {
      this.agent.get(HemsServer).state.result = JSON.stringify(await execute('tv-1', 'set'));
    }
  }
}
class TVPlayback extends MediaPlaybackServer {
  async play() {
    const command = tvCommandOrThrow();
    if (command.playback !== 'playing') throw new Error('TV play outside prepared target');
    if (isTvFinalStep(command, 'playback')) this.agent.get(HemsServer).state.result = JSON.stringify(await execute('tv-1', 'set'));
    return { status: 0 };
  }
  async pause() {
    const command = tvCommandOrThrow();
    if (command.playback !== 'paused') throw new Error('TV pause outside prepared target');
    if (isTvFinalStep(command, 'playback')) this.agent.get(HemsServer).state.result = JSON.stringify(await execute('tv-1', 'set'));
    return { status: 0 };
  }
  async stop() {
    const command = tvCommandOrThrow();
    if (command.playback !== 'stopped') throw new Error('TV stop outside prepared target');
    if (isTvFinalStep(command, 'playback')) this.agent.get(HemsServer).state.result = JSON.stringify(await execute('tv-1', 'set'));
    return { status: 0 };
  }
}
class TVMediaInput extends MediaInputServer {
  async selectInput({ index }) {
    const command = tvCommandOrThrow();
    if (TV_INPUTS.indexOf(command.input) !== index) throw new Error('TV input outside prepared target');
    if (isTvFinalStep(command, 'input')) this.agent.get(HemsServer).state.result = JSON.stringify(await execute('tv-1', 'set'));
  }
}

const node = await ServerNode.create({ id: 'hems-bridge', network: { port },
  commissioning: { passcode, discriminator }, basicInformation: basicInformation('HEMS bridge') });
const aggregator = await node.add(new Endpoint(AggregatorEndpoint, { id: 'appliances', number: 1 }));
const washer = await aggregator.add(new Endpoint(LaundryWasherDevice.with(WasherOperations, HemsServer, BridgedDeviceBasicInformationServer), {
  id: 'washer-1', number: 2, bridgedDeviceBasicInformation: { nodeLabel: 'Virtual washer', uniqueId: 'hems-washer-1', reachable: false },
  hemsTask: { snapshot: '', result: '', clusterRevision: 1 },
  operationalState: { operationalStateList: [0, 1, 2, 3].map(operationalStateId => ({ operationalStateId })), operationalState: 0,
    phaseList: ['Wash', 'Rinse', 'Spin'], currentPhase: null, operationalError: { errorStateId: 0 } },
}));
const ac = await aggregator.add(new Endpoint(RoomAirConditionerDevice.with(ACOnOff, ACThermostat, HemsServer, BridgedDeviceBasicInformationServer), {
  id: 'ac-1', number: 3, bridgedDeviceBasicInformation: { nodeLabel: 'Virtual AC', uniqueId: 'hems-ac-1', reachable: false },
  hemsTask: { snapshot: '', result: '', clusterRevision: 1 },
  thermostat: { controlSequenceOfOperation: 0, systemMode: 0, occupiedCoolingSetpoint: 2700, localTemperature: 3000,
    minCoolSetpointLimit: 1600, maxCoolSetpointLimit: 3000, absMinCoolSetpointLimit: 1600, absMaxCoolSetpointLimit: 3000 },
}));
const bulb = await aggregator.add(new Endpoint(ColorTemperatureLightDevice.with(BulbOnOff, BulbLevel, BulbColor, HemsServer, BridgedDeviceBasicInformationServer), {
  id: 'bulb-1', number: 4, bridgedDeviceBasicInformation: { nodeLabel: 'Virtual living room bulb', uniqueId: 'hems-bulb-1', reachable: false },
  hemsTask: { snapshot: '', result: '', clusterRevision: 1 },
  onOff: { onOff: false },
  levelControl: { currentLevel: 254 },
  colorControl: { colorMode: 2, enhancedColorMode: 2, colorTemperatureMireds: 370,
    colorTempPhysicalMinMireds: 154, colorTempPhysicalMaxMireds: 370,
    coupleColorTempToLevelMinMireds: 154 },
}));
const curtain = await aggregator.add(new Endpoint(WindowCoveringDevice.with(CurtainCovering, HemsServer, BridgedDeviceBasicInformationServer), {
  id: 'curtain-1', number: 5, bridgedDeviceBasicInformation: { nodeLabel: 'Virtual living room curtain', uniqueId: 'hems-curtain-1', reachable: false },
  hemsTask: { snapshot: '', result: '', clusterRevision: 1 },
  windowCovering: {
    type: 2,
    endProductType: 5,
    currentPositionLiftPercent100ths: 10000,
    targetPositionLiftPercent100ths: 10000,
    currentPositionLiftPercentage: 100,
  },
}));
const tv = await aggregator.add(new Endpoint(BasicVideoPlayerDevice.with(TVOnOff, TVPlayback, TVMediaInput, TVLevel, HemsServer, BridgedDeviceBasicInformationServer), {
  id: 'tv-1', number: 6, bridgedDeviceBasicInformation: { nodeLabel: 'Virtual living room TV', uniqueId: 'hems-tv-1', reachable: false },
  hemsTask: { snapshot: '', result: '', clusterRevision: 1 },
  onOff: { onOff: false },
  levelControl: { currentLevel: volumeToLevel(25), minLevel: 0, maxLevel: 254 },
  mediaPlayback: { currentState: 2 },
  mediaInput: {
    inputList: TV_INPUTS.map((name, index) => ({ index, inputType: 4, name, description: `Living room ${name}` })),
    currentInput: 0,
  },
}));

endpoints.set('washer-1', washer);
endpoints.set('ac-1', ac);
endpoints.set('bulb-1', bulb);
endpoints.set('curtain-1', curtain);
endpoints.set('tv-1', tv);

const ALL_DEVICES = ['washer-1', 'ac-1', 'bulb-1', 'curtain-1', 'tv-1'];
const subscribe = () => mqttClient.subscribe(ALL_DEVICES.flatMap(device => ['state', 'result'].map(kind => `${prefix}/devices/${device}/${kind}`)), { qos: 1 });
mqttClient.on('connect', subscribe);
let updates = Promise.resolve();
mqttClient.on('message', (topic, bytes) => {
  if (bytes.length > 65536) return;
  try {
    const item = JSON.parse(bytes.toString('utf8')), kind = topic.split('/').at(-1), device = topic.split('/').at(-2);
    if (!endpoints.has(device) || item.device_id !== device) return;
    if (kind === 'result') { pending.get(item.command_id)?.(item); pending.delete(item.command_id); return; }
    snapshots.set(device, item);
    const endpoint = endpoints.get(device);
    updates = updates.then(async () => {
      await endpoint.set({ hemsTask: { snapshot: JSON.stringify(item) }, bridgedDeviceBasicInformation: { reachable: true } });
      if (device === 'washer-1') {
        await endpoint.set({ operationalState: { operationalState: item.status === 'fault' ? 3 : item.status === 'running' ? 1 : 0,
          currentPhase: item.status === 'running' ? Math.min(2, Math.floor(item.progress * 3)) : null } });
      } else if (device === 'bulb-1') {
        await endpoint.set({ onOff: { onOff: item.power }, levelControl: { currentLevel: item.level },
          colorControl: { colorTemperatureMireds: item.mired, colorMode: 2 } });
      } else if (device === 'curtain-1') {
        const curLift = percentToLift100ths(item.position);
        const tgtLift = percentToLift100ths(item.target);
        await endpoint.set({ windowCovering: {
          currentPositionLiftPercent100ths: curLift,
          targetPositionLiftPercent100ths: tgtLift,
          currentPositionLiftPercentage: Math.round(curLift / 100),
        } });
      } else if (device === 'tv-1') {
        await endpoint.set({
          onOff: { onOff: item.power },
          levelControl: { currentLevel: volumeToLevel(item.volume) },
          mediaPlayback: { currentState: TV_PLAYBACK_TO_STATE[item.playback] ?? 2 },
          mediaInput: { currentInput: Math.max(0, TV_INPUTS.indexOf(item.input)) },
        });
      } else {
        await endpoint.set({ onOff: { onOff: item.status === 'running' }, thermostat: {
          localTemperature: Math.round(item.temperature_c * 100), occupiedCoolingSetpoint: Math.round(item.target_c * 100),
          systemMode: item.status === 'running' ? 3 : 0 } });
      }
    }).catch(error => console.error('State update failed:', error.message));
  } catch (error) { console.error('Ignored invalid MQTT message:', error.message); }
});
mqttClient.on('error', error => console.error('MQTT:', error.message));
if (mqttClient.connected) subscribe();
await node.start();
emit({ ready: true, role: 'bridge', port });
let stopping = false;
async function stop() { if (stopping) return; stopping = true; mqttClient.end(true); await node.close(); process.exit(0); }
process.on('SIGINT', stop); process.on('SIGTERM', stop);
