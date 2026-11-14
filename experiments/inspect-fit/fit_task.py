"""Run: inspect eval fit_task.py --model mockllm/model (inside the spike VM)."""
from inspect_ai import Task, task
from inspect_ai.dataset import Sample
from inspect_ai.scorer import includes
from inspect_ai.solver import solver
from inspect_ai.util import sandbox


@solver
def probe():
    async def solve(state, generate):
        checks = {
            "kernel": "uname -r",
            "sidecar": "curl -s -o /dev/null -w '%{http_code}' --max-time 5 http://10.252.1.2:4000/",
            "readonly": "touch /x 2>&1 || echo readonly",
        }
        out = []
        for name, cmd in checks.items():
            r = await sandbox().exec(["sh", "-c", cmd])
            out.append(f"{name}={r.stdout.strip()}")
        state.output.completion = " ".join(out)
        return state
    return solve


@task
def fit():
    return Task(dataset=[Sample(input="probe", target="gvisor")], solver=probe(),
                scorer=includes(), sandbox=("docker", "compose.yaml"))
