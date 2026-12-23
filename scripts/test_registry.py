#!/usr/bin/env python3
"""registry.py 의 테스트. 모델 등록, 서빙 상태, 프로세스 사이의 잠금."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import registry
from fakes import SCRIPTS, write
from fixtures import ProjectTest

MANIFEST = {
    "model_id": "base-v2proplus",
    "parent_model_id": None,
    "dataset_version": None,
    "weights_sha256": {"gpt": "0" * 64, "sovits": "f" * 64},
    "config": {},
    "eval_summary": {},
    "status": "staging",
    "created_at": "2026-12-23T00:00:00Z",
}


class ManifestSchemaTests(unittest.TestCase):
    def test_a_complete_manifest_has_no_errors(self) -> None:
        self.assertEqual(registry.manifest_errors(MANIFEST), [])

    def test_every_broken_field_is_named(self) -> None:
        cases = {
            "model_id": "../밖",
            "dataset_version": "최신",
            "weights_sha256": {"gpt": "0" * 64},
            "config": [],
            "eval_summary": {"gate": {"passed": "yes", "baseline": "base-v2proplus", "at": "2026-12-23T00:00:00Z"}},
            "status": "live",
            "created_at": 20261223,
            "owner": "누구",
        }
        for field, value in cases.items():
            with self.subTest(field=field):
                errors = registry.manifest_errors({**MANIFEST, field: value})
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(field, errors[0])

    def test_a_missing_field_is_named(self) -> None:
        for field in MANIFEST:
            with self.subTest(field=field):
                errors = registry.manifest_errors({k: v for k, v in MANIFEST.items() if k != field})
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(field, errors[0])


class RegisterTests(ProjectTest):
    def register(self, model_id: str, voice: int = 100, **fields) -> dict:
        return registry.register(self.project, model_id, *self.weights(model_id, voice), **fields)

    def test_a_new_model_gets_its_own_copy_of_the_weights_and_waits_in_staging(self) -> None:
        # given
        gpt, sovits = self.weights("ft-1", 201)
        # when
        registry.register(self.project, "ft-1", gpt, sovits, dataset_version="dataset-v20261223", config={"epochs": 8})
        original, _ = gpt.read_bytes(), gpt.unlink()
        # then
        manifest = registry.load_manifest(self.project, "ft-1")
        self.assertEqual(manifest["status"], "staging")
        self.assertEqual(manifest["dataset_version"], "dataset-v20261223")
        self.assertEqual(manifest["config"], {"epochs": 8})
        self.assertEqual(self.project.weights("ft-1")[0].read_bytes(), original)
        registry.verify_weights(self.project, "ft-1")

    def test_a_registered_model_is_never_replaced(self) -> None:
        self.register("ft-1", voice=201)
        with self.assertRaises(registry.Rejected):
            self.register("ft-1", voice=202)
        self.assertEqual(json.loads(self.project.weights("ft-1")[0].read_text(encoding="utf-8"))["voice"], 201)

    def test_copying_a_large_model_does_not_make_a_rollback_wait(self) -> None:
        # given
        copy, free = shutil.copyfile, []

        def look_and_copy(source: Path, target: Path) -> None:
            lock = registry.Lock(self.project, "state")
            free.append(lock.acquire())
            lock.release()
            copy(source, target)

        # when
        with mock.patch.object(shutil, "copyfile", look_and_copy):
            self.register("ft-1")
        # then
        self.assertEqual(free, [True, True])

    def test_a_shared_folder_on_windows_does_not_lose_a_finished_model(self) -> None:
        # given: 권한을 바꿀 수 없고, 백신이 막 쓴 파일을 읽는 동안은 폴더의 이름도 바꿀 수 없다
        rename, scans = Path.rename, [1, 2]

        def rename_after_the_scan(path: Path, target: Path) -> Path:
            if scans:
                raise PermissionError(scans.pop())
            return rename(path, target)

        # when
        with mock.patch.object(Path, "chmod", side_effect=PermissionError), mock.patch.object(Path, "rename", rename_after_the_scan):
            self.register("ft-1")
        # then
        registry.verify_weights(self.project, "ft-1")

    def test_a_refused_model_leaves_nothing_behind(self) -> None:
        with self.assertRaises(registry.InputError):
            self.register("ft-1", dataset_version="최신")
        self.assertEqual(list(self.project.models.glob("*")), [])

    def test_altered_weights_are_refused(self) -> None:
        self.register("ft-1")
        sovits = self.project.weights("ft-1")[1]
        sovits.chmod(0o644)
        write(sovits, "changed")
        with self.assertRaisesRegex(registry.Rejected, "sovits.pth"):
            registry.verify_weights(self.project, "ft-1")

    def test_an_unknown_model_is_an_input_error(self) -> None:
        with self.assertRaises(registry.InputError):
            registry.load_manifest(self.project, "ft-9")


class ServingStateTests(ProjectTest):
    def setUp(self) -> None:
        super().setUp()
        for model_id in ("base", "ft-1", "ft-2"):
            registry.register(self.project, model_id, *self.weights(model_id, 100))

    def change(self, **fields) -> dict:
        return registry.change_state(self.project, "test", lambda state: fields)

    def statuses(self) -> dict[str, str]:
        return {m["model_id"]: m["status"] for m in registry.manifests(self.project)}

    def test_nothing_is_served_at_first(self) -> None:
        state = registry.load_state(self.project)
        self.assertEqual((state["prod"], state["canary"], state["canary_weight"]), (None, None, 0))

    def test_manifest_status_follows_what_is_served(self) -> None:
        self.change(prod="base", canary="ft-1", canary_weight=10)
        self.assertEqual(self.statuses(), {"base": "prod", "ft-1": "canary", "ft-2": "staging"})
        self.change(prod="ft-1", previous_prod="base", canary=None, canary_weight=0)
        self.assertEqual(self.statuses(), {"base": "archived", "ft-1": "prod", "ft-2": "staging"})

    def test_every_change_is_numbered_and_logged(self) -> None:
        first = self.change(prod="base")
        second = self.change(canary="ft-1")
        self.assertEqual(second["revision"], first["revision"] + 1)
        last = registry.events(self.project)[-1]
        self.assertEqual((last["event"], last["revision"], last["canary"]), ("test", second["revision"], "ft-1"))

    def test_a_refused_change_changes_nothing(self) -> None:
        before = self.change(prod="base"), registry.events(self.project)

        def refuse(state: dict) -> dict:
            raise registry.Rejected("조건이 맞지 않는다")

        with self.assertRaises(registry.Rejected):
            registry.change_state(self.project, "test", refuse)
        self.assertEqual((registry.load_state(self.project), registry.events(self.project)), before)


class LockTests(ProjectTest):
    HOLD = """import registry, sys
lock = registry.Lock(registry.Project(sys.argv[1]), "gpu")
print(lock.acquire(), flush=True)
sys.stdin.read()"""

    def test_a_lock_held_by_another_process_is_not_taken_and_ends_with_that_process(self) -> None:
        # given
        holder = subprocess.Popen(
            [sys.executable, "-c", self.HOLD, str(self.project.root)],
            cwd=SCRIPTS, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        )
        self.addCleanup(holder.communicate)
        self.assertEqual(holder.stdout.readline().strip(), b"True")
        lock = registry.Lock(self.project, "gpu")
        # when / then: 풀지 않고 강제로 끝나도 운영체제가 풀어 준다
        self.assertFalse(lock.acquire())
        holder.kill()
        self.assertTrue(lock.acquire(wait=5))
        lock.release()


if __name__ == "__main__":
    unittest.main()
