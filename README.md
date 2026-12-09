# Junction Zero

Junction Zero is an AI and 5G prototype for **safer emergency access at a hospital junction**. It is built on
[Athena OS](docs/athena-platform.md), a general vision platform. Existing surveillance can watch vehicles, but it
cannot tell normal congestion from an emerging safety incident. Junction Zero adds three kinds of intelligence:
**contextual** (identify vans and ambulances; separate queuing, movement and obstruction), **predictive** (anticipate
queue growth and emergency-lane obstruction before it escalates) and **decision** (recommend a feasible intervention
and verify that it worked). The demo follows one chain: **Observe, Predict, Detect, Assess, Respond and verify**.
All footage is simulated (SUMO plus a browser renderer). It illustrates the concept and is not measured field data.

The five demo scenarios: `normal-traffic` (01 Normal conditions), `growing-queue` (02 Emerging congestion),
`blocked-access` (03 Vehicle stalled), `ambulance-blocked` (04 Ambulance approaching) and `junction-zero-full`
(05 Coordinated response).

## Demo video

[`media/demo/Junction_Zero_Highlights_Natural_5G.mp4`](media/demo/Junction_Zero_Highlights_Natural_5G.mp4)
(subtitles: `.srt` next to it). The recorded clips behind the scenarios are in [`media/clips/`](media/README.md).

## Run it locally

You need **Python 3.13** and either [uv](https://docs.astral.sh/uv/) or plain `pip`. Node.js is not needed (the
viewer bundles are committed). FFmpeg is only needed for the optional recorded-video pipeline (see below).
Commands run from the repository root. Keep the data folder outside the repository.

### macOS / Linux

```bash
uv venv --python 3.13 .venv-web
uv pip install --python .venv-web/bin/python -r web/requirements.txt numpy
export DJANGO_DEBUG=1
export ATHENA_DATA_HOME="$HOME/.junction-zero-data"
.venv-web/bin/python web/manage.py migrate --noinput
.venv-web/bin/python web/manage.py createsuperuser
.venv-web/bin/python web/manage.py runserver 127.0.0.1:8000 --noreload
```

Without uv: `python3.13 -m venv .venv-web && .venv-web/bin/pip install -r web/requirements.txt numpy`.

### Windows (PowerShell)

```powershell
py -3.13 -m venv .venv-web
.\.venv-web\Scripts\python.exe -m pip install -r web\requirements.txt numpy
$env:DJANGO_DEBUG = "1"
$env:ATHENA_DATA_HOME = "$env:USERPROFILE\.junction-zero-data"
.\.venv-web\Scripts\python.exe web\manage.py migrate --noinput
.\.venv-web\Scripts\python.exe web\manage.py createsuperuser
.\.venv-web\Scripts\python.exe web\manage.py runserver 127.0.0.1:8000 --noreload
```

`ATHENA_DATA_HOME` holds the SQLite database, media and cache; use the same value in every terminal that runs a
management command. `createsuperuser` asks for a username and password for your local login (you can also create
the first account at <http://127.0.0.1:8000/setup/>). Without `DJANGO_DEBUG=1` the server expects a production
setup (see `web/DEPLOYMENT.md`).

### Open the demo

Sign in at <http://127.0.0.1:8000/login/>, then open:

| URL | What it shows |
| --- | --- |
| `/junction` | Junction view with example data |
| `/junction/pitch` | Pitch walkthrough of the five scenarios with the rules running |
| `/junction/simulation` | Isometric simulation; pick any scenario with `?scenario=<id>` (for example `growing-queue`) |
| `/junction/recorded` | Two-camera recorded footage mapped onto one road plan (needs the pipeline below) |
| `/junction/incidents` | Incident list, evidence, response and clearance |

The pitch, simulation and incident pages work right after `migrate`. `/junction/recorded` is empty until the clips
have been processed.

### Optional: process the recorded clips

The recorded view is filled by the evaluation pipeline, which trains small detectors, runs the real workers on the
clips and stores two-camera match sets. It needs PyTorch (see `web/requirements-autolabel.txt`), FFmpeg
(`brew install ffmpeg`, or `winget install Gyan.FFmpeg`), Node.js (to render training clips with
`web/scripts/simulated-footage/render.mjs`) and a long run. Use a dedicated data folder, never your everyday one.
From `web/`, in this order: `junction_phase01_run.py`, `junction_phase05_train.py`, then
`junction_phase05_detect.py` (once per camera), `junction_phase05_run.py` and `junction_phase06_run.py`, passing
`--footage ../media/clips` where a script takes `--footage`. Each script's docstring lists its exact arguments, and
the phase pages in [`docs/junction-zero/`](docs/junction-zero/README.md) describe the results. This pipeline was not
re-run when this README was written; the commands above it were.

## Tests

```bash
DJANGO_DEBUG=1 ATHENA_DATA_HOME="$(mktemp -d)" .venv-web/bin/python web/manage.py test projects
```

## More

[Junction Zero docs](docs/junction-zero/README.md) | [Athena platform overview](docs/athena-platform.md) |
[Roadmap](ROADMAP.md) | [Security](SECURITY.md) | [License](LICENSE) (Apache-2.0)
