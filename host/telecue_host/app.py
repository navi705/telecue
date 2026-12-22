"""Entry point: Chrome starts this process when the extension connects, and closes its stdin when the
extension disconnects or Chrome exits."""
import argparse
import logging
import os
import threading

from . import __version__, logs, messaging, updater

log = logging.getLogger("telecue")


def _warm_up():
    """Import yt-dlp in the background so the first link resolves without that delay."""
    try:
        import yt_dlp  # noqa: F401
    except Exception:  # noqa: BLE001
        log.exception("yt-dlp does not import")
        updater.discard_overlay()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="telecue-host")
    parser.add_argument("--verbose", action="store_true")
    # Chrome passes the caller's origin (and on Windows --parent-window=N); nothing to do with them.
    args, _ = parser.parse_known_args(argv)

    logs.setup(args.verbose)
    ytdlp_version = updater.activate()
    channel = messaging.stdio_channel()
    log.info("telecue host %s, yt-dlp %s, pid %s", __version__, ytdlp_version, os.getpid())
    threading.Thread(target=_warm_up, name="warm-up", daemon=True).start()

    from . import media, resolver, sponsorblock
    from .account import Account
    from .devices import DeviceManager
    from .fetch import Fetcher
    from .hotkeys import Hotkeys
    from .player import Player
    from .proxy import ProxyServer

    player = None

    def devices_changed():
        if player is not None:
            player.post("devices_changed")

    proxy, fetcher = ProxyServer(), Fetcher()
    devices = DeviceManager(devices_changed)
    # Both run in the hotkey thread: hand them to the player's own thread.
    hotkeys = Hotkeys(on_press=lambda action: player.post("hotkey", action),
                      on_status=lambda status: player.post("hotkey_status", status))
    account = resolver.account = Account(channel.send, lambda: player.settings.youtube_login)
    player = Player(channel.send, devices, proxy, fetcher, resolve_fn=resolver.resolve_page,
                    prepare_fn=media.prepare, fresh_fn=resolver.fresh_format,
                    sponsor_fn=sponsorblock.segments, more_fn=resolver.playlist_after,
                    hotkeys=hotkeys, account=account)
    hotkeys.start()  # registers nothing until the extension's hello brings the settings

    def read_loop():
        while True:
            try:
                msg = channel.read()
            except messaging.BadMessage as e:
                log.warning("ignored a bad message from Chrome: %s", e)
                continue
            except ValueError as e:  # broken framing: nothing sensible can follow
                log.error("bad message from Chrome: %s", e)
                msg = None
            if msg is None:
                log.info("Chrome closed the connection")
                player.post("quit")
                return
            if isinstance(msg, dict):
                player.post("cmd", msg)

    threading.Thread(target=read_loop, name="stdin", daemon=True).start()
    updater.start(ytdlp_version, enabled=lambda: player.settings.auto_update,
                  on_ready=lambda v: channel.send({"type": "toast", "level": "info",
                                                   "code": "update_ready", "params": {"version": v}}))
    try:
        player.run()
    finally:
        log.info("shutting down")
        hotkeys.stop()
        proxy.stop()
        fetcher.shutdown()
        devices.close()
        logging.shutdown()
    # pychromecast and zeroconf threads may linger; the process has nothing left to do.
    os._exit(0)
