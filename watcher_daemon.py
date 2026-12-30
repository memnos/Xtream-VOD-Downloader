import time

from palantreel.core import ensure_download_tree_permissions
from palantreel.convert_4k_movies import is_pending_4k_running, tick_pending_4k_convert
from palantreel.servers.emby_watcher import get_watcher
from palantreel.servers.library_strm_watch import tick_library_strm_watch
from palantreel.strm.scheduler import tick_strm_scheduler


def main() -> None:
    ensure_download_tree_permissions()
    watcher = get_watcher()
    while True:
        try:
            tick_pending_4k_convert()
            tick_library_strm_watch()
            watcher.start_if_needed()
            if not is_pending_4k_running():
                tick_strm_scheduler()
        except Exception as exc:
            print(f"[watcher_daemon] errore: {exc}", flush=True)
        time.sleep(15)


if __name__ == "__main__":
    main()
