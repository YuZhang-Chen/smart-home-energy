import { ServerNode, ClientBehavior, Seconds, ControllerBehavior } from '@matter/main';
import { Read, Invoke, Write } from '@matter/protocol';
import { OperationalState } from '@matter/types/clusters/operational-state';
import { OnOff } from '@matter/types/clusters/on-off';
import { Thermostat } from '@matter/types/clusters/thermostat';
import { LevelControl } from '@matter/types/clusters/level-control';
import { ColorControl } from '@matter/types/clusters/color-control';
import { WindowCovering } from '@matter/types/clusters/window-covering';
import { MediaPlayback } from '@matter/types/clusters/media-playback';
import { MediaInput } from '@matter/types/clusters/media-input';
import { deflateRawSync } from 'node:zlib';
import { createInterface } from 'node:readline';
import { Hems, root, emit, port, passcode, discriminator, basicInformation } from './common.mjs';

const HemsClient = ClientBehavior(Hems);
const node = await ServerNode.create(ServerNode.RootEndpoint.with(ControllerBehavior), { id: 'hems-controller',
  network: { port: port + 1 }, controller: { adminFabricLabel: 'HEMS local', ble: false },
  commissioning: { enabled: false }, basicInformation: basicInformation('HEMS controller') });
await node.start();
let peer = [...node.peers].find(item => item.lifecycle.isCommissioned);
if (!peer) peer = await node.peers.commission({ discriminator, passcode, timeout: Seconds(40),
  onAttestationFailure: () => true, discoveryCapabilities: { onIpNetwork: true, ble: false } });
await peer.start();

const numbers = { 'washer-1': 2, 'ac-1': 3, 'bulb-1': 4, 'curtain-1': 5, 'tv-1': 6 };
const STATE_VERSIONED = new Set(['bulb-1', 'curtain-1', 'tv-1']);
const TV_INPUTS = ['HDMI1', 'HDMI2', 'HDMI3', 'HDMI4'];
const TV_PLAYBACK_TO_STATE = { playing: 0, paused: 1, stopped: 2 };
const percentToLift100ths = percent => Math.max(0, Math.min(10000, Math.round((100 - Number(percent)) * 100)));
const volumeToLevel = volume => Math.max(0, Math.min(254, Math.round(Number(volume) * 254 / 100)));

async function phase(name, work) {
  try { return await work(); }
  catch (error) { throw new Error(`${name}: ${error.message}`, { cause: error }); }
}

async function read(device) {
  const number = numbers[device];
  if (!number) throw new Error('Unknown device');
  // Force an actual Matter read. Cached attributes cannot prove connectivity.
  for (const attribute of STATE_VERSIONED.has(device) ? ['snapshot'] : ['snapshot', 'result'])
    await phase(`${device} Hems.${attribute} read`, async () => {
      for await (const _ of peer.interaction.read({ ...Read(Read.Attribute({ endpoint: number, cluster: Hems,
        attributes: attribute })), includeKnownVersions: true }));
    });
  const values = peer.endpoints.for(number).stateOf(HemsClient);
  if (device === 'bulb-1') {
    for (const [cluster, attributes] of [[OnOff, ['onOff']], [LevelControl, ['currentLevel']],
                                         [ColorControl, ['colorTemperatureMireds', 'colorMode']]])
      await phase(`${device} ${cluster.name} read`, async () => {
        for await (const _ of peer.interaction.read({ ...Read(Read.Attribute({ endpoint: number, cluster, attributes })), includeKnownVersions: true }));
      });
    const on = peer.endpoints.for(number).stateOf(ClientBehavior(OnOff)).onOff;
    const level = peer.endpoints.for(number).stateOf(ClientBehavior(LevelControl)).currentLevel;
    const mired = peer.endpoints.for(number).stateOf(ClientBehavior(ColorControl)).colorTemperatureMireds;
    if (values.snapshot) {
      const item = JSON.parse(values.snapshot);
      if (item.power !== on || item.level !== level || item.mired !== mired) {
        emit({ kind: 'health', device_id: device, connected: false, error: 'Bulb cluster state differs from device' });
        return;
      }
    }
  } else if (device === 'curtain-1') {
    await phase(`${device} WindowCovering read`, async () => {
      for await (const _ of peer.interaction.read({ ...Read(Read.Attribute({ endpoint: number, cluster: WindowCovering,
        attributes: ['currentPositionLiftPercent100ths', 'targetPositionLiftPercent100ths'] })), includeKnownVersions: true }));
    });
    const lift = peer.endpoints.for(number).stateOf(ClientBehavior(WindowCovering)).currentPositionLiftPercent100ths;
    if (values.snapshot) {
      const item = JSON.parse(values.snapshot);
      if (percentToLift100ths(item.position) !== lift) {
        emit({ kind: 'health', device_id: device, connected: false, error: 'Curtain cluster state differs from device' });
        return;
      }
    }
  } else if (device === 'tv-1') {
    for (const [cluster, attributes] of [[OnOff, ['onOff']], [LevelControl, ['currentLevel']],
                                         [MediaPlayback, ['currentState']], [MediaInput, ['currentInput']]])
      await phase(`${device} ${cluster.name} read`, async () => {
        for await (const _ of peer.interaction.read({ ...Read(Read.Attribute({ endpoint: number, cluster, attributes })), includeKnownVersions: true }));
      });
    const on = peer.endpoints.for(number).stateOf(ClientBehavior(OnOff)).onOff;
    const level = peer.endpoints.for(number).stateOf(ClientBehavior(LevelControl)).currentLevel;
    const playback = peer.endpoints.for(number).stateOf(ClientBehavior(MediaPlayback)).currentState;
    const currentInput = peer.endpoints.for(number).stateOf(ClientBehavior(MediaInput)).currentInput;
    if (values.snapshot) {
      const item = JSON.parse(values.snapshot);
      if (item.power !== on || volumeToLevel(item.volume) !== level ||
          (TV_PLAYBACK_TO_STATE[item.playback] ?? 2) !== playback ||
          Math.max(0, TV_INPUTS.indexOf(item.input)) !== currentInput) {
        emit({ kind: 'health', device_id: device, connected: false, error: 'TV cluster state differs from device' });
        return;
      }
    }
  }
  if (values.snapshot) emit({ kind: 'state', device_id: device, item: JSON.parse(values.snapshot) });
  if (!STATE_VERSIONED.has(device) && values.result) emit({ kind: 'result', device_id: device, item: JSON.parse(values.result) });
  emit({ kind: 'health', device_id: device, connected: true });
}

async function invoke(endpoint, cluster, command, fields) {
  for await (const result of peer.interaction.invoke(Invoke({ endpoint, cluster, command, ...(fields === undefined ? {} : { fields }) }))) {
    if (result.kind?.includes('status') && result.status?.status) throw new Error('Matter operation rejected');
  }
}

async function send(command) {
  const endpoint = numbers[command.device_id];
  if (!endpoint || Date.parse(command.expires_at) <= Date.now()) throw new Error('Invalid or expired command');
  const packed = deflateRawSync(Buffer.from(JSON.stringify(command))).toString('base64');
  const count = Math.ceil(packed.length / 500);
  for (let index = 0; index < count; index++) await phase('Hems prepare', () => invoke(endpoint, Hems, 'prepare', {
    id: command.command_id, index, count, chunk: packed.slice(index * 500, (index + 1) * 500) }));
  if (command.device_id === 'bulb-1' && command.action === 'set') {
    const transitionTime = Math.round(command.duration_seconds * 10);
    if (command.mired !== null) await phase('ColorControl moveToColorTemperature', () => invoke(endpoint, ColorControl, 'moveToColorTemperature', {
      colorTemperatureMireds: command.mired, transitionTime,
      optionsMask: { executeIfOff: true }, optionsOverride: { executeIfOff: true } }));
    if (command.power === false) await phase('OnOff off', () => invoke(endpoint, OnOff, 'off'));
    else if (command.level !== null) await phase('LevelControl moveToLevelWithOnOff', () => invoke(endpoint, LevelControl, 'moveToLevelWithOnOff', {
      level: command.level, transitionTime,
      optionsMask: { executeIfOff: false }, optionsOverride: { executeIfOff: false } }));
    else if (command.power === true) await phase('OnOff on', () => invoke(endpoint, OnOff, 'on'));
  } else if (command.device_id === 'curtain-1' && command.action === 'set') {
    await phase('WindowCovering goToLiftPercentage', () => invoke(endpoint, WindowCovering, 'goToLiftPercentage', {
      liftPercent100thsValue: percentToLift100ths(command.target_position) }));
  } else if (command.device_id === 'curtain-1' && command.action === 'stop') {
    await phase('WindowCovering stopMotion', () => invoke(endpoint, WindowCovering, 'stopMotion'));
  } else if (command.device_id === 'tv-1' && command.action === 'set') {
    if (command.input !== null) await phase('MediaInput selectInput', () => invoke(endpoint, MediaInput, 'selectInput', {
      index: Math.max(0, TV_INPUTS.indexOf(command.input)) }));
    if (command.volume !== null) await phase('LevelControl moveToLevel', () => invoke(endpoint, LevelControl, 'moveToLevel', {
      level: volumeToLevel(command.volume), transitionTime: 0, optionsMask: {}, optionsOverride: {} }));
    if (command.playback !== null) {
      const cmd = command.playback === 'playing' ? 'play' : command.playback === 'paused' ? 'pause' : 'stop';
      await phase(`MediaPlayback ${cmd}`, () => invoke(endpoint, MediaPlayback, cmd));
    }
    if (command.power !== null) {
      await phase(`OnOff ${command.power ? 'on' : 'off'}`, () => invoke(endpoint, OnOff, command.power ? 'on' : 'off'));
    } else if (command.input === null && command.volume === null && command.playback === null && command.muted !== null) {
      // Mute-only updates still invoke LevelControl with current level to trigger the prepared Hems context.
      const curLevel = peer.endpoints.for(endpoint).stateOf(ClientBehavior(LevelControl)).currentLevel ?? volumeToLevel(25);
      await phase('LevelControl moveToLevel (mute)', () => invoke(endpoint, LevelControl, 'moveToLevel', {
        level: curLevel, transitionTime: 0, optionsMask: {}, optionsOverride: {} }));
    }
  } else if (command.action === 'start' || command.action === 'stop') {
    if (command.device_id === 'washer-1') await invoke(endpoint, OperationalState, command.action);
    else {
      if (command.action === 'start') {
        const result = await peer.interaction.write(Write(Write.Attribute({ endpoint, cluster: Thermostat,
          attributes: 'occupiedCoolingSetpoint', value: Math.round(command.plan.constraints.target_c * 100) })));
        if (result.some?.(entry => entry.status?.status)) throw new Error('Thermostat write rejected');
      }
      await invoke(endpoint, OnOff, command.action === 'start' ? 'on' : 'off');
    }
  } else await invoke(endpoint, Hems, 'auxiliary');
  await new Promise(resolve => setTimeout(resolve, 250));
  await read(command.device_id);
}

emit({ ready: true, role: 'controller' });
let chain = Promise.resolve(), stopping = false;
const enqueue = work => { chain = chain.then(work).catch(error => console.error('Matter:', error.stack || error.message)); };
const lines = createInterface({ input: process.stdin });
lines.on('line', line => enqueue(async () => {
  let request;
  try {
    if (line.length > 65536) throw new Error('Request too large');
    request = JSON.parse(line);
    if (request.op === 'command') await send(request.command);
    else if (request.op === 'read') await read(request.device_id);
    else throw new Error('Unknown controller operation');
    emit({ id: request.id, ok: true });
  } catch (error) {
    console.error('Matter request failed:', error.stack || error.message);
    const command = request?.command;
    if (command && STATE_VERSIONED.has(command.device_id)) emit({ kind: 'result', device_id: command.device_id, item: {
      command_id: command.command_id, action_id: command.action_id, accepted: false,
      message: error.message, boot_id: command.expected_boot,
      state_version: command.expected_state_version, device_id: command.device_id, protocol_version: 2,
    } });
    emit({ id: request?.id, ok: false, device_id: request?.command?.device_id || request?.device_id, error: error.message });
  }
}));
let polling = false;
const timer = setInterval(() => {
  if (polling || stopping) return;
  polling = true;
  enqueue(async () => {
    try { for (const device of Object.keys(numbers)) await read(device); }
    catch (error) { for (const device of Object.keys(numbers)) emit({ kind: 'health', device_id: device, connected: false, error: error.message }); }
    finally { polling = false; }
  });
}, 1000);
async function stop() { if (stopping) return; stopping = true; clearInterval(timer); await node.close(); process.exit(0); }
lines.on('close', stop);
process.on('SIGINT', stop); process.on('SIGTERM', stop);
