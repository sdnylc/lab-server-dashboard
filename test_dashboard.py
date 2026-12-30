import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import server


class DashboardTests(unittest.TestCase):
    def test_card_allocation_without_compute_process(self):
        allocations = server.gpu_allocations(
            "JobId=12 JobName=train\n   Nodes=GPU0 CPU_IDs=1 Mem=512 GRES=gpu:3(IDX:0,2-3)")
        jobs = [dict(job_id="12", name="train", state="RUNNING", node_or_reason="gpu0",
                     user="alice", gpu_count=3)]
        gpus = [dict(index=i, processes=[], util_percent=0) for i in range(4)]
        gpus[2]["processes"] = [dict(job_id="12")]
        slurm = dict(jobs=jobs, allocations=allocations)
        server.build_gpu_nodes([dict(name="gpu0", gpus=gpus)], slurm, dict(nodes=["gpu0"]))
        self.assertEqual([g["status"] for g in gpus], ["allocated", "idle", "active", "allocated"])
        self.assertEqual(gpus[0]["allocated_jobs"][0]["user"], "alice")
        slurm["allocations"] = None
        server.build_gpu_nodes([dict(name="gpu0", gpus=gpus)], slurm, dict(nodes=["gpu0"]))
        self.assertEqual(gpus[0]["status"], "unknown")

    def test_pid_lookup_fills_only_missing_job_ids(self):
        metadata = server.parse_gpu_process_meta(
            "100|alice|Alice|12\n101|alice|Alice|",
            "PID JOBID STEPID\n100 99 batch\n101 12 batch\n102 14 0",
        )
        self.assertEqual([metadata[p]["job_id"] for p in (100, 101, 102)], ["12", "12", "14"])

    def test_partial_node_details_preserve_sinfo(self):
        merged = server.merge_slurm_nodes(
            {"gpu0": {"state": "drained", "memory_mb": 8192, "cpus": {"total": 16}}},
            {"gpu0": {"state": "idle+drain", "memory": {"used_mb": 2048, "total_mb": None},
                      "cpus": {"total": None, "allocated": 2}}},
        )["gpu0"]
        self.assertEqual(merged["state"], "drained")
        self.assertEqual(merged["memory"]["available_mb"], 6144)
        self.assertEqual(merged["cpus"]["total"], 16)

    def test_same_name_and_array_jobs_are_not_guessed(self):
        jobs = [dict(user="a", display_user="Same", job_id="7_" + i, name=i) for i in "12"]
        processes = [dict(user="b", display_user="Same"), dict(job_id="7"), dict(job_id="7_2")]
        server.annotate_gpu_process_jobs([{"processes": processes}], jobs)
        self.assertNotIn("job_name", processes[0])
        self.assertNotIn("job_name", processes[1])
        self.assertEqual(processes[2]["job_name"], "2")

    def test_queue_error_is_not_idle(self):
        node, = server.build_gpu_nodes([], {"jobs_error": True, "nodes": {"gpu0": {"gpu_total": 8}}},
                                       {"nodes": ["gpu0"]})
        self.assertIsNone(node["gpu_used"])
        self.assertIsNone(node["gpu_free"])

    def test_job_title_with_separator(self):
        data = "1|alice|train|eval|RUNNING|0:10|1|gpu1|gres/gpu:4|normal|1001"
        with patch.object(server, "run_command", return_value={"ok": True, "stdout": data}):
            job, = server.parse_squeue({"ssh": {"enabled": False}})["jobs"]
        self.assertEqual((job["name"], job["gpu_count"], job["uid"]), ("train|eval", 4, "1001"))

    def test_shared_refresh_and_retry(self):
        started = threading.Event()
        release = threading.Event()
        calls = []

        def collect(config):
            calls.append(config)
            started.set()
            release.wait(3)
            if config == "fail":
                raise RuntimeError("offline")
            return config

        refresh = server.Refresh(collect)
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(refresh.get, "first")
            self.assertTrue(started.wait(2))
            threading.Timer(0.1, release.set).start()
            self.assertEqual(refresh.get("second"), "first")
            self.assertEqual(first.result(), "first")
        self.assertEqual(calls, ["first"])
        with self.assertRaises(RuntimeError):
            refresh.get("fail")
        self.assertEqual(refresh.get("recovered"), "recovered")
