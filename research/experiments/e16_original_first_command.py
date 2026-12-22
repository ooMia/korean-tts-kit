"""원본 PR 77 의 README 첫 명령을 문서에 적힌 그대로 PowerShell 에서 실행한다.

사용법: python e16_original_first_command.py pwsh
"""
import os, re, subprocess, sys, tempfile
from pathlib import Path

md = (Path(__file__).resolve().parents[1] / "baseline/til-pr77-00fc20a/README.md").read_text(encoding="utf-8")
cmd = next(b for b in re.findall(r"```bash\n(.*?)```", md, re.S) if "prepare_prompts.py" in b and "--input" in b)
print(cmd)
with tempfile.TemporaryDirectory() as d:
    script = Path(d) / "first.ps1"
    script.write_text(cmd, encoding="utf-8-sig")
    env = dict(os.environ, NO_COLOR="1", POWERSHELL_TELEMETRY_OPTOUT="1", DOTNET_SYSTEM_GLOBALIZATION_INVARIANT="1")
    p = subprocess.run([os.environ.get("PWSH", "pwsh"), "-NoProfile", "-File", str(script)], cwd=d, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
out = re.sub(r"\x1b\[[0-9;]*m", "", p.stdout + p.stderr).replace(d, "<작업>")
print(f"PowerShell exit {p.returncode}\n{out.strip()}")
