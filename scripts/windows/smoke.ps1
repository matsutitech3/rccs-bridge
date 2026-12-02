# Quick end-to-end check against the running stack.
$ErrorActionPreference = "Stop"
$port = 8080
$h = Invoke-RestMethod "http://127.0.0.1:$port/api/health"
"health ok=$($h.ok) cards=$($h.counts.capabilities) needs=$($h.counts.needs) llm=$($h.llm.available)"
$body = @{ text = "We want to cut wind tunnel testing with unsteady full-vehicle CFD. 風洞試験を減らしたい。"; k = 3 } | ConvertTo-Json
$r = Invoke-RestMethod "http://127.0.0.1:$port/api/match" -Method Post -ContentType "application/json; charset=utf-8" -Body ([Text.Encoding]::UTF8.GetBytes($body))
"top team: $($r.ranking[0].team)  priority=$($r.priority)  quadrant=$($r.quadrant)"
if ($r.ranking[0].team_id -ne "tsubokura-cpus") { throw "unexpected top team" }
"unit tests inside the container:"
docker compose exec -T api python -m pytest -q /app/tests
