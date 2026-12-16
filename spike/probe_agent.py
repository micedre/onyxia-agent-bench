"""Agent de sonde de la phase 0 (docs/harbor-rewrite-plan.md) : pas de modele.

Dans le pod AGENT, il note ce qu'il voit (uid, role, visibilite du Secret, etat git initial),
ecrit et commite `probe.txt`, puis dort `sleep_sec` secondes. Avec `sleep_sec` superieur au
timeout de la tache, il sert a verifier l'annulation : la ligne « after-sleep » ne doit jamais
apparaitre et les lignes precedentes doivent etre rapatriees quand meme.
"""
from __future__ import annotations

from harbor.agents.base import BaseAgent
from harbor.agents.options import AgentOptions
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

T = "/logs/agent/bench-transcript.ndjson"

PROBE_SCRIPT = f"""
set -e
mkdir -p /logs/agent
secret=false; [ -n "$BENCH_SPIKE_TOKEN" ] && secret=true
echo "{{\\"probe\\":\\"start\\",\\"uid\\":$(id -u),\\"role\\":\\"$BENCH_SANDBOX_ROLE\\",\\"secret\\":$secret,\\"pwd\\":\\"$(pwd)\\"}}" >> {T}
git status --porcelain > /logs/agent/initial_status.txt
git rev-list --count HEAD > /logs/agent/initial_commits.txt
ls -la /logs /tests /opt/bench-lib /tmp/bench-cell > /logs/agent/listing.txt 2>&1 || true
echo probe > probe.txt
git add probe.txt
git commit -q -m "probe commit"
echo '{{"probe":"committed"}}' >> {T}
"""


class ProbeOptions(AgentOptions):
    sleep_sec: int = 0


class ProbeAgent(BaseAgent):
    options_model = ProbeOptions

    @staticmethod
    def name() -> str:
        return "bench-probe"

    def version(self) -> str:
        return "0"

    async def setup(self, environment: BaseEnvironment) -> None:
        return None

    async def run(self, instruction: str, environment: BaseEnvironment,
                  context: AgentContext) -> None:
        res = await environment.exec(PROBE_SCRIPT)
        if res.return_code != 0:
            raise RuntimeError(f"sonde en echec (rc={res.return_code}) : {res.stderr}")
        sleep_sec = self.options.sleep_sec  # type: ignore[union-attr]
        if sleep_sec:
            await environment.exec(f"sleep {sleep_sec}; echo '{{\"probe\":\"after-sleep\"}}' >> {T}")
        context.metadata = {"probe": "done"}
