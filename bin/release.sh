#!/usr/bin/env bash
# Heroku release phase (Procfile `release:`). Runs on the new slug in a one-off dyno before any
# dyno boots on it, so new code never takes traffic ahead of its schema or config. Any failure
# fails the release: Heroku doesn't deploy it, and the current release keeps serving.
#
# The current release keeps serving while this runs, so every migration has to work with the
# code already live (docs/DEPLOYMENT.md, "Migrations run before the new code").
#
# Heroku also runs this on config var changes and rollbacks, so it only holds commands that are
# safe on old code: migrate leaves newer migrations applied, and add_config only writes. The
# sync_fpl_values and sync_feature_flags syncs delete what the running code doesn't know, so they
# run after real deploys instead (.github/actions/heroku-post-release).
set -euo pipefail

echo "release: migrate"
python manage.py migrate --noinput

echo "release: add_config --all"
python manage.py add_config --all
