"""Colab 런북의 셀이 IPython(Colab 이 쓰는 해석기)에서 문법 오류 없이 읽히는지 본다. 실행하지는 않는다."""
import ast, re
from pathlib import Path
from IPython.core.inputtransformer2 import TransformerManager

ROOT = Path(__file__).resolve().parents[2]
for name, base in (("원본", ROOT / "research/baseline/til-pr77-00fc20a"), ("현재", ROOT / "pipeline")):
    bad = []
    cells = re.findall(r"```(?:python|bash)\n(.*?)```", (base / "notebooks/colab_t4_quickstart.md").read_text(encoding="utf-8"), re.S)
    for body in cells:
        try:
            ast.parse(TransformerManager().transform_cell(body))
        except SyntaxError as e:
            bad.append(f"셀 {re.search(r'셀 (\d+)', body)[1]} {e.lineno}번째 줄")
    print(f"{name}: 셀 {len(cells)}개, 문법 오류 {bad or '없음'}")
