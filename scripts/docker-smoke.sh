#!/usr/bin/env bash
# Smoke-test a running `docker compose up` stack: health, the web app, and one full
# profile -> job -> tailor -> PDF round trip through the web origin's /api.
set -euo pipefail
WEB="${WEB:-http://localhost:5174}"
API="${API:-http://localhost:8010}"
FIXTURES="$(cd "$(dirname "$0")/../backend/tests/fixtures" && pwd)"
H=(-H "Content-Type: application/json" -H "X-RT-Client: docker-smoke")

curl -fsS "$WEB/api/health" | grep -q '"db":"ok"'
curl -fsS "$API/health" | grep -q '"db":"ok"'
curl -fsS "$WEB/applications" | grep -q '<div id="root">'

profile_id=$(curl -fsS "${H[@]}" --data @"$FIXTURES/profile_sample.json" "$WEB/api/profiles" | jq -r .id)
job_id=$(jq -Rs '{jd_text: .}' "$FIXTURES/jds/data_engineer.txt" \
  | curl -fsS "${H[@]}" --data @- "$WEB/api/jobs/analyze" | jq -r .job_id)
tailored_id=$(jq -n --arg p "$profile_id" --arg j "$job_id" '{profile_id: $p, job_id: $j}' \
  | curl -fsS "${H[@]}" --data @- "$WEB/api/tailor" | jq -r .tailored_id)
curl -fsS -o /tmp/rt-smoke.pdf "$WEB/api/tailored/$tailored_id/pdf"
head -c 5 /tmp/rt-smoke.pdf | grep -q '%PDF-'
echo "docker smoke test passed (tailored resume $tailored_id)"
