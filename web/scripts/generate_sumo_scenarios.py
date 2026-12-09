#!/usr/bin/env python3
"""Run the local SUMO cases and export browser replay scenes (stdlib only)."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'examples/junction-zero/sumo'
OUTPUT = ROOT / 'web/projects/static/projects/sumo-replays'
SCENARIOS = ('normal-traffic', 'blocked-access', 'permitted-stop', 'approaching-conflict', 'car-breakdown',
             'signal-queue', 'growing-queue', 'ambulance-blocked', 'junction-zero-full', 'junction-zero-full-failed',
             'ambulance-traffic')
LANES_VERSION = 'junction-lanes-1'
# The signal-controlled junction (phase 05) is a separate network so the phase 01-04 replays keep their sources.
NETWORKS = {'junction.net.xml': [], 'junction-signal.net.xml': ['--tls.set', 'junction', '--tls.default-type', 'static']}
# Stop lines and protected-zone links are road facts the lane rule needs; SUMO lane shapes give the rest.
LANE_DOWNSTREAM = {'west-in': ['east-out', 'hospital-out'], 'east-in': ['west-out', 'hospital-out'],
                   'hospital-in': ['west-out', 'east-out']}


def vehicle_centre(x: float, y: float, angle: float, length: float, origin: tuple[float, float]):
    """SUMO uses front-bumper XY and clockwise degrees from north; Three uses centre XZ."""
    radians = math.radians(angle)
    return (x - math.sin(radians) * length / 2 - origin[0],
            -(y - math.cos(radians) * length / 2 - origin[1]), -radians)


def read_tracks(fcd: Path, routes: Path, origin: tuple[float, float]):
    route_root = ET.parse(routes).getroot()
    types = {item.attrib['id']: item.attrib for item in route_root.findall('vType')}
    definitions = {item.attrib['id']: types[item.attrib['type']] for item in route_root.findall('vehicle')}
    tracks = {identifier: [] for identifier in definitions}
    for _, element in ET.iterparse(fcd, events=('end',)):
        if element.tag != 'timestep':
            continue
        time = float(element.attrib['time'])
        for vehicle in element.findall('vehicle'):
            item = vehicle.attrib
            identifier = item['id']
            if identifier not in tracks:
                raise ValueError(f'Unknown vehicle in FCD: {identifier}')
            x, z, heading = vehicle_centre(float(item['x']), float(item['y']), float(item['angle']),
                                           float(definitions[identifier]['length']), origin)
            speed = float(item['speed'])
            angle = math.radians(float(item['angle']))
            values = dict(time=time, x=x, z=z, heading=heading, speed=speed,
                          vx=math.sin(angle) * speed, vz=-math.cos(angle) * speed)
            tracks[identifier].append({key: round(value, 5) for key, value in values.items()})
        element.clear()
    if any(not track for track in tracks.values()):
        raise ValueError('Every configured vehicle must appear in the replay.')
    return tracks, definitions


def road_point(x: float, y: float, origin: tuple[float, float]):
    return round(x - origin[0], 3), round(-(y - origin[1]), 3)


def lane_geometry(network: Path, origin: tuple[float, float]) -> dict:
    """Each normal lane as a straight centre line in road coordinates, with its travel direction and stop line."""
    root = ET.parse(network).getroot()
    lanes = []
    for edge in root.findall('edge'):
        if edge.attrib.get('function') == 'internal':
            continue
        for lane in edge.findall('lane'):
            points = [tuple(map(float, item.split(','))) for item in lane.attrib['shape'].split()]
            start, end = road_point(*points[0], origin), road_point(*points[-1], origin)
            identifier = edge.attrib['id']
            incoming = edge.attrib['to'] == 'junction'
            lanes.append({'id': identifier, 'sumo_lane': lane.attrib['id'], 'start': list(start), 'end': list(end),
                          'width': float(lane.attrib.get('width', 3.2)), 'speed_limit_mps': float(lane.attrib['speed']),
                          'approach': incoming, 'stop_line_at_end': incoming,
                          'downstream': LANE_DOWNSTREAM.get(identifier, []),
                          'signal_group': identifier if incoming else None})
    lanes.sort(key=lambda item: item['id'])
    shape = root.find("junction[@id='junction']").attrib['shape']
    box = [road_point(*map(float, item.split(',')), origin) for item in shape.split()]
    xs, zs = [p[0] for p in box], [p[1] for p in box]
    return {'version': LANES_VERSION, 'coordinate_system': 'road frame: metres, X east, Z = -SUMO y, junction centre at 0,0',
            'lanes': lanes, 'junction_box': {'min_x': min(xs), 'max_x': max(xs), 'min_z': min(zs), 'max_z': max(zs)},
            'source': 'SUMO network lane shapes (junction.nod.xml, junction.edg.xml)'}


def signal_timeline(network: Path, additional: Path | None, duration: float) -> dict | None:
    """Per approach lane, the signal colour over the replay from the active static program, or None."""
    root = ET.parse(network).getroot()
    programs = root.findall('tlLogic')
    if additional is not None:
        programs += ET.parse(additional).getroot().findall('tlLogic')
    if not programs:
        return None
    program = programs[-1]  # SUMO runs the last loaded program
    links: dict = {}
    for connection in root.findall('connection'):
        if connection.attrib.get('tl') == 'junction':
            links.setdefault(connection.attrib['from'], []).append(int(connection.attrib['linkIndex']))
    phases = [(float(item.attrib['duration']), item.attrib['state']) for item in program.findall('phase')]
    cycle = sum(length for length, _ in phases)
    lanes = {}
    for lane, indices in sorted(links.items()):
        rows = []
        t = -float(program.attrib.get('offset', 0))
        while t < duration:
            for length, state in phases:
                colours = {state[index] for index in indices}
                colour = 'green' if colours & {'G', 'g'} else 'amber' if colours & {'y', 'Y'} else 'red'
                start, end = max(t, 0.0), min(t + length, duration)
                if end > start:
                    if rows and rows[-1]['state'] == colour:
                        rows[-1]['to'] = round(end, 3)
                    else:
                        rows.append({'state': colour, 'from': round(start, 3) + 0.0, 'to': round(end, 3)})
                t += length
            if cycle <= 0:
                break
        lanes[lane] = rows
    return {'source': 'scenario record: SUMO static signal program', 'program_id': program.attrib.get('programID'),
            'cycle_seconds': cycle, 'lanes': lanes}


def binary(name: str, directory: Path | None):
    local = (directory or ROOT / '.venv-sumo/bin') / name
    found = str(local) if local.is_file() else shutil.which(name)
    if not found:
        raise SystemExit(f'{name} is missing. Install eclipse-sumo==1.29.0 in .venv-sumo first.')
    return found


def run(command: list[str]):
    result = subprocess.run(command, cwd=ROOT, text=True, capture_output=True, check=True)
    if result.stderr.strip():
        # Unexpected simulation warnings must be reviewed, not hidden in an export.
        raise RuntimeError(result.stderr.strip())
    return result.stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bin-dir', type=Path, help='Directory containing sumo and netconvert')
    parser.add_argument('--artifacts', type=Path, default=ROOT.parent / 'artifacts/sumo')
    args = parser.parse_args()
    sumo, netconvert = (binary(name, args.bin_dir) for name in ('sumo', 'netconvert'))
    version = run([sumo, '--version']).splitlines()[0]
    for name, options in NETWORKS.items():
        output = SOURCE / 'network' / name
        run([netconvert, '--node-files', str(SOURCE / 'network/junction.nod.xml'), '--edge-files',
             str(SOURCE / 'network/junction.edg.xml'), '--output-file', str(output), '--lefthand', '--no-turnarounds',
             *options])
        # netconvert's generated comment includes wall-clock time and local paths; exclude it.
        output.write_text(re.sub(r'<!--.*?-->\s*', '', output.read_text(), flags=re.S))
    network = SOURCE / 'network/junction.net.xml'
    junction = ET.parse(network).getroot().find("junction[@id='junction']")
    origin = (float(junction.attrib['x']), float(junction.attrib['y']))
    OUTPUT.mkdir(parents=True, exist_ok=True)
    (OUTPUT / 'lanes.json').write_text(json.dumps(lane_geometry(network, origin), indent=2) + '\n')
    args.artifacts.mkdir(parents=True, exist_ok=True)
    base = runpy.run_path(str(ROOT / 'web/projects/junction_data.py'))['simulation_scene']()
    manifest = {'engine': version, 'seed': 42, 'step_seconds': 0.2, 'scenarios': []}
    for scenario in SCENARIOS:
        folder = SOURCE / 'scenarios' / scenario
        metadata = json.loads((folder / 'metadata.json').read_text())
        config = ET.parse(folder / 'scenario.sumocfg').getroot()
        duration = float(config.find('time/end').attrib['value'])
        scenario_network = (folder / config.find('input/net-file').attrib['value']).resolve()
        additional = config.find('input/additional-files')
        additional_path = folder / additional.attrib['value'] if additional is not None else None
        fcd = args.artifacts / f'{scenario}.fcd.xml'
        tripinfo = args.artifacts / f'{scenario}.tripinfo.xml'
        collisions = args.artifacts / f'{scenario}.collisions.xml'
        run([sumo, '-c', str(folder / 'scenario.sumocfg'), '--fcd-output', str(fcd),
             '--tripinfo-output', str(tripinfo), '--collision-output', str(collisions), '--precision', '4'])
        if ET.parse(collisions).getroot().findall('collision'):
            raise ValueError(f'Unexpected SUMO collision in {scenario}')
        tracks, definitions = read_tracks(fcd, folder / 'routes.rou.xml', origin)
        scene = json.loads(json.dumps(base))
        scene['title'] = metadata['title'] + ' · SUMO'
        scene['coordinate_system']['type'] = 'sumo-road-plane'
        scene['coordinate_system']['description'] = 'SUMO metres, translated to junction centre. Vehicle centres, not front bumpers. No camera calibration.'
        scene['layout']['bounds']['min_z'] = -40
        scene['layout']['roads'][0].update(width=80, depth=6.4)
        scene['layout']['roads'][1].update(x=0, z=-17.5, width=6.4, depth=35)
        scene['layout']['zones'][0].update(width=6.4, description='Demonstration protected zone on the hospital access road.')
        scene['view'] = {'zoom': 1.35, 'target': {'x': 0, 'z': -9}}
        scene['simulation'].update(duration_seconds=int(duration) if duration.is_integer() else duration, kind='sumo-replay', source='sumo', engine=version,
                                   scenario_id=scenario, description=metadata['description'],
                                   chapters=metadata['chapters'], permitted_vehicle_ids=metadata['permitted_vehicle_ids'])
        source_paths = [scenario_network, folder/'scenario.sumocfg', folder/'routes.rou.xml', folder/'metadata.json']
        if additional_path is not None:
            source_paths.append(additional_path)
        source_hash = hashlib.sha256(b''.join(path.read_bytes() for path in source_paths)).hexdigest()
        scene['replay'] = {'step_seconds': 0.2, 'seed': 42, 'source_sha256': source_hash,
                           'position_reference': 'vehicle-centre',
                           'active_at_end_ids': [identifier for identifier, track in tracks.items() if track[-1]['time'] >= duration - 0.2 - 1e-6],
                           'tracks': tracks}
        signals = signal_timeline(scenario_network, additional_path, duration)
        if signals is not None:
            scene['signals'] = signals
        templates = {vehicle['kind']: vehicle for vehicle in base['vehicles']}
        templates['ambulance'] = dict(templates['van'], kind='ambulance')
        scene['vehicles'] = []
        default_names = {'van-01': 'Delivery van', 'car-01': 'Eastbound car', 'car-02': 'Westbound car',
                         'ambulance-01': 'Ambulance'}
        for identifier, definition in definitions.items():
            kind = {'delivery': 'van', 'emergency': 'ambulance'}.get(definition.get('vClass'), 'car')
            vehicle = json.loads(json.dumps(templates[kind]))
            vehicle.update(id=identifier, kind=kind,
                           name=metadata.get('vehicle_labels', {}).get(identifier, default_names.get(identifier, identifier)))
            vehicle.update({key: float(definition[key]) for key in ('length', 'width', 'height')})
            vehicle.update({key: tracks[identifier][0][key] for key in ('x', 'z', 'heading', 'speed')})
            vehicle['description'] = ('SUMO vehicle with a demonstration stop permit.' if identifier in metadata['permitted_vehicle_ids']
                                      else 'SUMO vehicle telemetry. Not a camera detection.')
            if kind == 'ambulance':
                vehicle['emergency'] = True
            scene['vehicles'].append(vehicle)
        scene['incidents'][0]['vehicle_id'] = metadata.get('incident_vehicle_id', scene['vehicles'][0]['id'])
        scene['incidents'][0]['description'] = 'The stop rule checks SUMO telemetry. Operator decisions stay in this browser session.'
        (OUTPUT / f'{scenario}.json').write_text(json.dumps(scene, separators=(',', ':'), ensure_ascii=False)+'\n')
        trips = ET.parse(tripinfo).getroot().findall('tripinfo')
        record = {'id': scenario, 'frames': {key: len(value) for key, value in tracks.items()},
                  'completed_trips': len(trips), 'active_at_end': sum(track[-1]['time'] >= duration - 0.2 - 1e-6 for track in tracks.values()),
                  'collisions': 0, 'source_sha256': source_hash}
        manifest['scenarios'].append(record)
        print(f'{scenario}: {sum(record["frames"].values())} vehicle samples, {len(trips)} completed trips, no collisions')
    (OUTPUT/'manifest.json').write_text(json.dumps(manifest, indent=2)+'\n')


if __name__ == '__main__':
    main()
