"""claude -p 서브프로세스 호출(구독 인증, CLAUDECODE 제거, 프롬프트는 stdin)."""
import os
import json
import subprocess
import tempfile

from . import ledger


def clean_env():
    env = dict(os.environ)
    env.pop("CLAUDECODE", None)
    return env


def call_claude(prompt: str, model: str = "sonnet", timeout: int = 900, *,
                setting_sources=None, env=None) -> str:
    if not ledger.active():
        options = {} if setting_sources is None and env is None else {"setting_sources": setting_sources, "env": env}
        return ledger.invoke("llm", 1, call_claude, prompt, model, timeout, **options)
    cmd = ["claude", "-p", "--model", model, "--output-format", "json"]
    if setting_sources is not None:
        cmd += ["--setting-sources", setting_sources]
    with tempfile.TemporaryDirectory(prefix="skill-loop-llm-",
                                     dir="/private/tmp" if setting_sources is not None else None) as cwd:  # 프로젝트 문맥 오염 방지
        p = subprocess.run(
            cmd,
            input=prompt, capture_output=True, text=True,
            timeout=timeout, env=clean_env() if env is None else env, cwd=cwd,
        )
    try:
        data = json.loads(p.stdout)
    except ValueError:
        if p.returncode == 0:
            raise
        data = {}
    ledger.set_cost(data.get("total_cost_usd"))
    if p.returncode != 0:
        raise RuntimeError("claude -p 실패(%d): %s" % (p.returncode, p.stderr[:500]))
    if data.get("is_error"):
        raise RuntimeError("claude -p 오류: %s" % str(data.get("result", ""))[:500])
    return data.get("result") or ""
