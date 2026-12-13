"""Best-effort Linux measurements for upload diagnostics. Never log source data."""
import logging
from pathlib import Path
from threading import get_ident


logger = logging.getLogger("uvicorn.error")


def log_pdf_memory(stage: str) -> None:
    try:
        fields = {}
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith(("VmRSS:", "VmHWM:")):
                key, value, _ = line.split()
                fields[key] = int(value)
        rss, peak = fields["VmRSS:"], fields["VmHWM:"]
    except (OSError, ValueError, KeyError):
        return
    try:
        container = int(Path("/sys/fs/cgroup/memory.current").read_text()) // 1024
    except (OSError, ValueError):
        container = None
    logger.info("[RAG] pdf stage=%s thread=%d rss_kib=%d process_peak_kib=%d container_kib=%s",
                stage, get_ident(), rss, peak, container)
