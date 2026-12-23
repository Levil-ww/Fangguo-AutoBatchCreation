from pathlib import Path
import json, winreg
from edge_id import ORIGIN, HOST


def register(root):
    host = root / "bridge" / "FangguoEdgeHost" / "FangguoEdgeHost.exe"
    if not host.exists():
        raise FileNotFoundError(host)
    manifest = host.parent / "host.json"
    manifest.write_text(
        json.dumps(
            dict(
                name=HOST,
                description="Fangguo Desktop",
                path=str(host),
                type="stdio",
                allowed_origins=[ORIGIN],
            ),
            indent=2,
        ),
        encoding="utf8",
    )
    with winreg.CreateKey(
        winreg.HKEY_CURRENT_USER,
        "Software\\Microsoft\\Edge\\NativeMessagingHosts\\" + HOST,
    ) as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, str(manifest))


if __name__ == "__main__":
    register(Path(__file__).resolve().parent)
