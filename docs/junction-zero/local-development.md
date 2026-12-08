# Local development with uv

## Workspace layout

```text
hackathon-safer-urban-mobility/
├── Athena-OS/                 # Git checkout of the fork
│   ├── .venv-web/             # Isolated Python packages; ignored by Git
│   └── docs/junction-zero/    # Integration documentation
└── .athena-data/              # Local SQLite database, media, and cache
```

The parent workspace can contain other project files. Git commands for the fork run inside `Athena-OS/`.

## First-time installation

From the parent workspace:

```bash
cd Athena-OS
uv venv --python 3.13 .venv-web
uv pip install --python .venv-web/bin/python -r web/requirements.txt numpy
DJANGO_DEBUG=1 ATHENA_DATA_HOME="$PWD/../.athena-data" \
  uv run --python .venv-web/bin/python web/manage.py migrate --noinput
```

The environment and migrations have already been created for this workspace. These commands document how to recreate the setup. Do not recreate an existing environment just to start the server.

## Start the console

From the Athena checkout, run:

```bash
DJANGO_DEBUG=1 ATHENA_DATA_HOME="$PWD/../.athena-data" \
  uv run --python .venv-web/bin/python \
  web/manage.py runserver 127.0.0.1:8000 --noreload
```

Open [the local console](http://127.0.0.1:8000/). On a fresh database, [first-run setup](http://127.0.0.1:8000/setup/) creates the administrator account. Stop the development server with `Ctrl+C` in its terminal. If this server is already running, use it rather than starting a second copy on the same port.

Use the same `ATHENA_DATA_HOME` setting for every management command and future worker. Omitting it uses Athena's default data folder under the user's home directory, which is a different instance.

## Isolation scope

Python packages are installed in the checkout's `.venv-web`, and application data is stored in the workspace's `.athena-data`. No global Python package installation is required. The development server binds to loopback.

This is Python dependency and application-data isolation, not a container or operating-system sandbox. uv may share its managed interpreter and download cache. FFmpeg tools, when used, are host executables. Keep local data, credentials, and virtual environments out of any future parent-workspace repository.

## Verification and current limits

On 8 December 2026, installation and migrations succeeded using Python 3.13.11. The running console returned:

| Check | Result |
| --- | --- |
| `/healthz` | HTTP 200; version 1.13.0, database and media available |
| `/api/version` | HTTP 200; Athena console 1.13.0 |
| `/setup/` | HTTP 200; first-run setup page |

The base web dependencies and NumPy are installed. FFmpeg and ffprobe were found on the host. Model training, inference, auto-labelling, and operation workers have not been started as part of this setup; their optional model dependencies have not been installed here. No AI provider has been configured by this setup.

The console starting successfully does not establish that vehicle detection or Junction Zero incident processing works. Use Athena's operation preflight and the [integration milestones](integration.md#build-sequence-and-acceptance-criteria) before attempting a recorded-video demonstration.
