#!/bin/sh
set -e

python -m opbase.provision.run_once
python -m opbase.targets.run_once
exec uvicorn opbase.asgi:app --host 0.0.0.0 --port 8080
