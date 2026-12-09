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
.venv-web/bin/python web/manage.py load_junction_demo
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
.\.venv-web\Scripts\python.exe web\manage.py load_junction_demo
.\.venv-web\Scripts\python.exe web\manage.py runserver 127.0.0.1:8000 --noreload
```

`load_junction_demo` needs no PyTorch, FFmpeg or pipeline run. It creates the user `junction-demo` and **prints its
password once** (choose your own with `--password <value>`), copies the ten simulated clips from `media/clips/`
into the data folder and loads the five scenarios with everything the dashboard shows: two-camera match sets,
queue and forecast analyses, incidents, recommendations, decisions and verifications. Running it again is safe;
`--reset` reloads the demo rows. `ATHENA_DATA_HOME` holds the SQLite database, media and cache; use the same value
in every terminal that runs a management command and keep it outside the repository. Without `DJANGO_DEBUG=1` the
server expects a production setup (see `web/DEPLOYMENT.md`). To use your own account instead, run
`createsuperuser` or open <http://127.0.0.1:8000/setup/>.

### Open the demo

Sign in as `junction-demo` at <http://127.0.0.1:8000/login/>, then open:

| URL | What it shows |
| --- | --- |
| `/junction` | Junction view with example data |
| `/junction/pitch` | Pitch walkthrough of the five scenarios with the rules running |
| `/junction/simulation` | Isometric simulation; pick any scenario with `?scenario=<id>` (for example `growing-queue`) |
| `/junction/recorded` | Operator dashboard: pick a scenario, play the two camera feeds mapped onto one road plan, with the timeline of forecasts, incidents, responders and verification |
| `/junction/incidents` | Incident list, evidence, response and clearance |
| `/junction/feeds` | Camera feeds: every simulated video in `media/clips/` and `media/simulated-feeds/`, playable in the page |

Camera feeds are served read-only from the repository's `media/` folder by the app itself, in development and in
production; set `ATHENA_FEEDS_ROOT` if that folder is not next to `web/`.

### Optional: process the recorded clips yourself

The demo data above was produced by the evaluation pipeline; you only need to run it to regenerate that data, which trains small detectors, runs the real workers on the
clips and stores two-camera match sets. It needs PyTorch (see `web/requirements-autolabel.txt`), FFmpeg
(`brew install ffmpeg`, or `winget install Gyan.FFmpeg`), Node.js (to render training clips with
`web/scripts/simulated-footage/render.mjs`) and a long run. Use a dedicated data folder, never your everyday one.
From `web/`, in this order: `junction_phase01_run.py`, `junction_phase05_train.py`, then
`junction_phase05_detect.py` (once per camera), `junction_phase05_run.py` and `junction_phase06_run.py`, passing
`--footage ../media/clips` where a script takes `--footage`. Each script's docstring lists its exact arguments, and
the phase pages in [`docs/junction-zero/`](docs/junction-zero/README.md) describe the results. This pipeline was not
re-run when this README was written; the commands above it were. To refresh the demo fixture from a processed
data folder (use a copy), see the docstring of `web/scripts/export_junction_demo.py`.

## Tests

```bash
DJANGO_DEBUG=1 ATHENA_DATA_HOME="$(mktemp -d)" .venv-web/bin/python web/manage.py test projects
```

## More

[Junction Zero docs](docs/junction-zero/README.md) | [Athena platform overview](docs/athena-platform.md) |
[Roadmap](ROADMAP.md) | [Security](SECURITY.md) | [License](LICENSE) (Apache-2.0)
