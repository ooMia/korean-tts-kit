"""Optional Playwright smoke test with a temporary gateway and drill fixtures."""

import json
import shutil
import sys
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from test_studio_api import TOKEN, WorkbenchPhase2Tests, make_snapshot, registry


def prepare(case):
    # Recreate steps 3 and 6 of docs/canary-drill.log with the local defaults.
    snapshot = make_snapshot(case.project, 12)
    schema = case.api("GET", "/api/runs/config")[1]["options_schema"]
    model = "ft-20261229-102536"
    gate = case.gate_record(model, cer={"baseline": 0.0, "candidate": 0.0, "difference": 0.0,
                                       "interval": [0, 0]}, rtf=0.001, p95_sec=0.008)
    case.add_candidate(model, gate=gate)
    for run, error in [("ft-20261229-102535", "CUDA out of memory"), (model, None)]:
        folder = case.project.data / "runs" / run
        folder.mkdir(parents=True)
        registry.write_json(folder / "job.json", {
            "model_id": run, "dataset_version": snapshot.name, "status": "failed" if error else "registered",
            "error": error, "started_at": "2026-12-29 10:25:" + run[-2:],
            "options": {key: field["default"] for key, field in schema["properties"].items()},
        })
    return model, snapshot.name


def check(case, page, output, name, model, dataset):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
    port = case.project.config["gateway"]["port"]
    page.goto(f"http://127.0.0.1:{port}/workbench/?tab=training#token={TOKEN}")

    def capture(view):
        page.mouse.move(0, 0)
        page.evaluate("scrollTo(0,0)")
        page.evaluate("document.fonts.ready")
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        page.screenshot(path=output / f"{name}-{view}.png")

    page.locator(".desk-record").last.click()
    page.wait_for_selector("#profileStatusTraining", state="attached")
    capture("history")
    page.click("#editRun")
    page.select_option("#compareModel", model)
    page.wait_for_function("document.querySelector('#compareRows').innerText.includes('CER')")
    page.click("#advancedTraining")
    page.fill("[name=sovits_epochs]", "5")
    capture("experiment")
    assert page.input_value("#compareBase") == "base"
    assert page.get_attribute("#compareBase option:disabled", "value") == model
    page.click("#historyView")
    page.click("#editRun")
    assert page.input_value("[name=sovits_epochs]") == "5"
    page.on("dialog", lambda dialog: dialog.accept())
    with patch.object(case.studio, "_start", return_value={"running": True}) as start:
        with page.expect_response(lambda response: response.url.endswith("/api/train")) as reply:
            page.click("#launchExperiment")
        assert reply.value.status == 200
        _, command = start.call_args.args
        assert Path(command[command.index("--bundle") + 1]).parent.name == dataset
        assert json.loads(command[command.index("--options") + 1])["sovits_epochs"] == 5
    assert not errors, errors


def main(output):
    output.mkdir(parents=True, exist_ok=False)
    WorkbenchPhase2Tests.setUpClass()
    case = WorkbenchPhase2Tests("test_training_contract_and_snapshot_retry")
    try:
        case.setUp()
        model, dataset = prepare(case)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=shutil.which("chromium"))
            for width, height in [(1440, 900), (390, 844)]:
                for theme in ["light", "dark"]:
                    page = browser.new_page(viewport={"width": width, "height": height}, color_scheme=theme)
                    page.set_default_timeout(5000)
                    check(case, page, output, f"{width}-{theme}", model, dataset)
                    page.close()
            browser.close()
    finally:
        case.doCleanups()
        WorkbenchPhase2Tests.tearDownClass()
    print("Training views OK")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
