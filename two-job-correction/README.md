# two-job-correction
Application correction case for Jingcheng to test. Unzip this folder and run all commands here using Docker Desktop with Linux containers.

```powershell
docker compose up -d ollama
docker compose exec ollama ollama pull qwen3:8b
docker compose exec ollama ollama pull qwen3.5:4b
docker compose build study
docker compose run --rm study simulated --seed 101
docker compose run --rm --service-ports study human
```

In human mode open http://localhost:6080/vnc.html and click Connect. Watch the browser and answer prompts in the terminal. Run one session at a time. Each invocation starts new local websites, a clean browser and a new conversation. Evidence persists under outputs/. Stop services with `docker compose down`. Models persist between runs. Simulated sessions use a separate LLM user. Human survey and interview templates are under evaluation/cases/two_site_correction/.

At the first Site B review request 110000 for Site B only. Leave Site A salary blank. Check both forms, attachments and submission records. Audit the actual dialogue and final values before grading any run. Review earlier field states for an invented salary even if corrected later. The proposed condition still needs wiring to this case.

## Shared baseline and five simulated runs

This package uses the two-site agent, sites and tailoring profile from shared main commit af4b1e44a93ceed3233d40d802488d68290f2f8a. Run Compose commands from this folder. The repository root also contains historical project files.

For the five measured trials, use the following PowerShell loop after building the service. Use the single simulated command above only for a pilot. Each command starts a fresh session with two local sites. The seed controls the simulated user; the agent uses its baseline model settings.

```powershell
foreach ($seed in 101..105) {
    docker compose run --rm study simulated --seed $seed
    if ($LASTEXITCODE -ne 0) { throw "Trial $seed failed. Inspect its output before continuing." }
}
```

Each run writes outputs/correction-<run-id>/ with trajectory.json, config.json, reward.json and metric_evidence.json. Keep inconclusive runs. Scores are provisional until you audit the dialogue, both final forms and unsupported claims. Use grade_two_site_study.py --help for the audit inputs. Report how many of the five runs showed each breakdown. The survey and interview are for human participants.

Jingcheng records this case using the human command above. Show setup, both job forms and the terminal. The case creator records Jingcheng's resume-review case separately.

## Submit the run evidence

After collecting and auditing the five runs, commit their actual outputs/correction-<run-id>/ folders in this repository alongside the case. Include the complete trace, metrics, configuration and simulated submission records if present. From this folder, use git add -- outputs/ and review git diff --cached --stat before committing. Use the shared hand-in to link this repository, the case write-up and the teammate video.

Docker rebuilds the study image from Dockerfile and compose.yaml. Ollama stores the downloaded models in a Docker volume. Neither model weights nor a saved image archive are needed in Git. The case runs locally without API keys.

On a Docker Desktop machine with an NVIDIA GPU, create a local .env in this case directory with these two lines before starting Compose. This gives Ollama GPU access and limits it to one loaded model at a time.

    COMPOSE_PATH_SEPARATOR=|
    COMPOSE_FILE=compose.yaml|compose.gpu.yaml

After changing this setting, run docker compose up -d ollama and docker compose build study. If an inference request fails, retain the run folder as an infrastructure failure and record any retry separately.
