# Run the Junction Zero prototype with uv

## Replay the two-camera run on another computer

Use this setup for the recorded product walkthrough. The console plays the saved simulated camera recordings and reads the detector results, mapped tracks, analyses, and incident history from SQLite.

You need Git access to the fork, `uv` with Python 3.13, a browser with WebGL for the map, and the separate `junction-zero-data.zip` handoff. The archive contains `projects.sqlite3` and `media/`. Keep that archive private and preserve both paths when you extract it. The checked-in viewer bundles run directly in the browser.

On macOS, Linux, or Windows with WSL, put the ZIP in the directory where you want the prototype and run:

```bash
git clone --branch main https://github.com/laurrence1921/Athena-OS.git
unzip junction-zero-data.zip
cd Athena-OS
uv venv --python 3.13 .venv-web
uv pip install --python .venv-web/bin/python -r web/requirements.txt

export ATHENA_DATA_HOME="$PWD/../junction-zero-data"
export DJANGO_DEBUG=1
.venv-web/bin/python web/manage.py migrate --noinput
.venv-web/bin/python web/manage.py changepassword junction-phase01-operator
.venv-web/bin/python web/manage.py runserver 127.0.0.1:8000 --noreload
```

Set a local password when `changepassword` prompts. The handoff retains the owner account and clears its password and sessions, so use `junction-phase01-operator` to see its runs. For a different database, sign in with the owner of the imported match sets and operations.

1. Open [Recorded junction](http://127.0.0.1:8000/junction/recorded) and sign in. You can check the server at [Health](http://127.0.0.1:8000/healthz).
2. Choose **junction-zero-full · west + east (simulated)**. Press **Play** to see both recordings follow the junction clock. Use **3D**, **Overhead**, and **Full screen** for the walkthrough.
3. Open [Incident review](http://127.0.0.1:8000/junction/incidents) to show the recorded detector overlays, **Access rule**, decision support, and the saved outcome. The `junction-zero-full-failed` run also shows a response where the lane stayed blocked.

For replay, leave the ML workers off. To process new clips, install FFmpeg and ffprobe, install the detector worker dependencies from `web/requirements-autolabel.txt`, and start `.venv-web/bin/python web/manage.py operation_worker` in a second terminal with the same data home and `DJANGO_DEBUG` settings. Queue a vehicle-access execution with the recording and its approved detector and recipe. Follow the [recorded-access evaluation](implementation/phase-01-recorded-blocked-access/README.md#evaluation) for a fresh run and [simulation setup](simulation.md#generate-the-sumo-replays) to regenerate input clips. Node and Playwright are build and rendering tools for those separate workflows.

## Workspace layout

```text
hackathon-safer-urban-mobility/
├── Athena-OS/                 # Git checkout of the fork
│   ├── .venv-web/             # Isolated Python packages; ignored by Git
│   └── docs/junction-zero/    # Integration documentation
└── .athena-data/              # Local SQLite database, media, and cache
```

The parent workspace can contain other project files.
Run Git commands for the fork inside `Athena-OS/`.

## First-time installation

The current workspace already has its Python environment and database tables.
Use this procedure only to create a new installation.

1. Open a terminal in the parent workspace.
2. Run these commands in sequence:

```bash
cd Athena-OS
uv venv --python 3.13 .venv-web
uv pip install --python .venv-web/bin/python -r web/requirements.txt numpy
DJANGO_DEBUG=1 ATHENA_DATA_HOME="$PWD/../.athena-data" \
  uv run --python .venv-web/bin/python web/manage.py migrate --noinput
```

Do not recreate the Python environment to start an existing installation.

## Start the console

1. Open a terminal in the Athena checkout.
2. Run this command:

```bash
DJANGO_DEBUG=1 ATHENA_DATA_HOME="$PWD/../.athena-data" \
  uv run --python .venv-web/bin/python \
  web/manage.py runserver 127.0.0.1:8000 --noreload
```

3. Open [the local console](http://127.0.0.1:8000/).
4. For a new database, create the administrator account on [the setup page](http://127.0.0.1:8000/setup/).

If the server is already running, use the existing server.
To stop the server, press `Ctrl+C` in its terminal.

Use the same `ATHENA_DATA_HOME` value for all management commands and workers.
Without this value, Athena uses its default data folder in the user's home directory.
That default folder belongs to a different application instance.

## Isolation

The `.venv-web` folder contains the Python packages for this checkout.
The `.athena-data` folder contains the application database, media, and cache.
The installation does not need global Python packages.
The server accepts connections through the local loopback address.

This setup separates Python packages and application data.
It is not a container or an operating-system sandbox.
uv can share its managed Python interpreter and download cache.
FFmpeg tools run as host programs.

Keep local data, credentials, and virtual environments out of a future repository for the parent workspace.

## Verification and current limits

Installation and database migrations succeeded with Python 3.13.11 on 8 December 2026.
The server returned these results:

| Check | Result |
| --- | --- |
| `/healthz` | HTTP 200; version 1.13.0; database and media available |
| `/api/version` | HTTP 200; Athena console 1.13.0 |
| `/setup/` | HTTP 200; administrator setup page |

The base web packages and NumPy are installed.
The host has FFmpeg and ffprobe.
This setup did not start training, inference, automatic labeling, or operation workers.
Their optional model packages are not installed in this environment.
This setup did not configure an AI provider.

A running console does not prove that vehicle detection or incident processing works.
Run Athena's operation preflight before a video demonstration.
Check the [phase completion requirements](integration.md#build-sequence-and-acceptance-criteria) before you report a working function.

## Junction view development

Open [Junction Zero](http://127.0.0.1:8000/junction) after sign-in.
The page uses example data and does not need a connected camera.
Open [the simulation](http://127.0.0.1:8000/junction/simulation) for playback and local incident review.
It also works without footage or model packages.
Use the scenario selector to load a prepared SUMO replay.
See [SUMO replay generation](simulation.md#generate-the-sumo-replays) for the isolated simulator setup and generation command.

The junction and generic model viewers share the existing local Three.js build tools.
From the Athena checkout, install the build packages:

```bash
npm ci --prefix web/scripts/twin-viewer
```

Build both viewers:

```bash
npm run build --prefix web/scripts/twin-viewer
```

To rebuild only the junction viewer, use `build:junction` in place of `build`.
Edit the viewer source files rather than the generated bundles.
Restart the development server after Python or template changes when it uses `--noreload`.

Run the targeted backend checks:

```bash
DJANGO_DEBUG=1 ATHENA_DATA_HOME="$PWD/../.athena-data" \
  uv run --python .venv-web/bin/python web/manage.py test \
  projects.tests_junction projects.tests_roles.EveryRouteDeclaresItsRole
```

The browser checks need Node, Playwright, and its Chromium browser.
The [existing browser setup guide](../../web/README.md#browser-smoke-test-a-real-browser-one-command) describes those tools.
Set `PLAYWRIGHT_NODE_MODULES` to the folder that contains the installed Playwright package.
For the current machine, run:

```bash
PLAYWRIGHT_NODE_MODULES=/tmp/athena-junction-qa/node_modules \
  uv run --python .venv-web/bin/python web/scripts/run_junction_browser.py \
  --artifacts ../artifacts/junction-zero
```

The runner creates a temporary database and account.
It stops its temporary server and removes the test data after the checks.
Screenshots and the report remain in the selected artifacts folder.
These checks verify the example interface, not vehicle detection or live camera operation.
The browser runner also checks the simulation, local review actions, and common laptop window heights.
