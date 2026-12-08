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
SCENARIOS = ('normal-traffic', 'blocked-access', 'permitted-stop', 'approaching-conflict', 'car-breakdown')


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
    network = SOURCE / 'network/junction.net.xml'
    run([netconvert, '--node-files', str(SOURCE / 'network/junction.nod.xml'), '--edge-files',
         str(SOURCE / 'network/junction.edg.xml'), '--output-file', str(network), '--lefthand', '--no-turnarounds'])
    # netconvert's generated comment includes wall-clock time and local paths; exclude it.
    network.write_text(re.sub(r'<!--.*?-->\s*', '', network.read_text(), flags=re.S))
    junction = ET.parse(network).getroot().find("junction[@id='junction']")
    origin = (float(junction.attrib['x']), float(junction.attrib['y']))
    OUTPUT.mkdir(parents=True, exist_ok=True)
    args.artifacts.mkdir(parents=True, exist_ok=True)
    base = runpy.run_path(str(ROOT / 'web/projects/junction_data.py'))['simulation_scene']()
    manifest = {'engine': version, 'seed': 42, 'step_seconds': 0.2, 'scenarios': []}
    for scenario in SCENARIOS:
        folder = SOURCE / 'scenarios' / scenario
        metadata = json.loads((folder / 'metadata.json').read_text())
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
        scene['simulation'].update(duration_seconds=60, kind='sumo-replay', source='sumo', engine=version,
                                   scenario_id=scenario, description=metadata['description'],
                                   chapters=metadata['chapters'], permitted_vehicle_ids=metadata['permitted_vehicle_ids'])
        source_paths = [network, folder/'scenario.sumocfg', folder/'routes.rou.xml', folder/'metadata.json']
        source_hash = hashlib.sha256(b''.join(path.read_bytes() for path in source_paths)).hexdigest()
        scene['replay'] = {'step_seconds': 0.2, 'seed': 42, 'source_sha256': source_hash,
                           'position_reference': 'vehicle-centre',
                           'active_at_end_ids': [identifier for identifier, track in tracks.items() if track[-1]['time'] >= 59.8],
                           'tracks': tracks}
        templates = {vehicle['kind']: vehicle for vehicle in base['vehicles']}
        scene['vehicles'] = []
        default_names = {'van-01': 'Delivery van', 'car-01': 'Eastbound car', 'car-02': 'Westbound car'}
        for identifier, definition in definitions.items():
            kind = 'van' if definition.get('vClass') == 'delivery' else 'car'
            vehicle = json.loads(json.dumps(templates[kind]))
            vehicle.update(id=identifier, kind=kind,
                           name=metadata.get('vehicle_labels', {}).get(identifier, default_names.get(identifier, identifier)))
            vehicle.update({key: float(definition[key]) for key in ('length', 'width', 'height')})
            vehicle.update({key: tracks[identifier][0][key] for key in ('x', 'z', 'heading', 'speed')})
            vehicle['description'] = ('SUMO vehicle with a demonstration stop permit.' if identifier in metadata['permitted_vehicle_ids']
                                      else 'SUMO vehicle telemetry. Not a camera detection.')
            scene['vehicles'].append(vehicle)
        scene['incidents'][0]['vehicle_id'] = metadata.get('incident_vehicle_id', scene['vehicles'][0]['id'])
        scene['incidents'][0]['description'] = 'The stop rule checks SUMO telemetry. Operator decisions stay in this browser session.'
        (OUTPUT / f'{scenario}.json').write_text(json.dumps(scene, separators=(',', ':'), ensure_ascii=False)+'\n')
        trips = ET.parse(tripinfo).getroot().findall('tripinfo')
        record = {'id': scenario, 'frames': {key: len(value) for key, value in tracks.items()},
                  'completed_trips': len(trips), 'active_at_end': sum(track[-1]['time'] >= 59.8 for track in tracks.values()),
                  'collisions': 0, 'source_sha256': source_hash}
        manifest['scenarios'].append(record)
        print(f'{scenario}: {sum(record["frames"].values())} vehicle samples, {len(trips)} completed trips, no collisions')
    (OUTPUT/'manifest.json').write_text(json.dumps(manifest, indent=2)+'\n')


if __name__ == '__main__':
    main()
