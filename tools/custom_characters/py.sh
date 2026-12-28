#!/bin/bash
cd "${SASRT_REPO:?set SASRT_REPO to this folder}"
PYTHONPATH=$(ls -d .venv/lib/python*/site-packages) exec out/custom_venv/bin/python "$@"
