"""Chạy một job cập nhật (deploy) tách khỏi tiến trình web.

    python -m apps.ops.runner <thư mục jobs> <job id>

Đọc <id>.json ({"steps": [{"title", "cmd": [...], "cwd"}]}), ghi output vào <id>.log, kết quả vào <id>.result.json.
Không import Django: trên máy chủ chạy qua `systemd-run` (ngoài cgroup của daphne) nên bước restart backend
không giết luôn job.
"""

import json
import subprocess
import sys
import time
from pathlib import Path


def main(jobs_dir: str, job_id: str) -> int:
    base = Path(jobs_dir)
    spec = json.loads((base / f"{job_id}.json").read_text(encoding="utf-8"))
    result = {"exit_code": 0, "failed_step": None}
    started = time.time()
    with open(base / f"{job_id}.log", "a", encoding="utf-8", errors="replace") as log:
        for step in spec["steps"]:
            log.write(f"\n==> {step['title']}\n$ {' '.join(step['cmd'])}\n")
            log.flush()
            try:
                proc = subprocess.Popen(step["cmd"], cwd=step.get("cwd"), stdout=log, stderr=subprocess.STDOUT,
                                        stdin=subprocess.DEVNULL)
                code = proc.wait(timeout=step.get("timeout", 1800))
            except FileNotFoundError:
                log.write(f"Không tìm thấy lệnh: {step['cmd'][0]}\n")
                code = 127
            except subprocess.TimeoutExpired:
                proc.kill()
                log.write("Quá thời gian, đã dừng.\n")
                code = 124
            if code != 0:
                log.write(f"\n✗ Lỗi ở bước \"{step['title']}\" (mã {code})\n")
                result = {"exit_code": code, "failed_step": step["title"]}
                break
        else:
            log.write(f"\n✓ Xong sau {time.time() - started:.0f} giây\n")
    (base / f"{job_id}.result.json").write_text(json.dumps(result), encoding="utf-8")
    return result["exit_code"]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
