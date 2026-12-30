import asyncio
import os
import plistlib
import sys
import time
from dataclasses import replace

from pymobiledevice3.common import get_home_folder
from pymobiledevice3.exceptions import RemotePairingCompletedError
from pymobiledevice3.lockdown import create_using_tcp, create_using_usbmux
from pymobiledevice3.pair_records import get_preferred_pair_record, get_remote_pairing_record_filename
from pymobiledevice3.remote.tunnel_service import RemotePairingLockdownService

from .config import STATE, Config
from .phone import Phone


def pin_host(path, identifier):
    with open(path, "rb") as f:
        record = plistlib.load(f)
    if record.get("host_identifier") == identifier:
        return False
    record["host_identifier"] = identifier
    tmp = f"{path}.tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
        plistlib.dump(record, f)
    os.replace(tmp, path)
    return True


async def lockdown(cfg, hosts):
    errors = []
    try:
        ld = await asyncio.wait_for(create_using_usbmux(serial=cfg.udid, autopair=False), 6)
        if ld.paired:
            return ld
        await ld.close()
        errors.append("usbmux: this Mac is not trusted by the iPhone")
    except Exception as e:
        errors.append(f"usbmux: {type(e).__name__}")
    record = await get_preferred_pair_record(cfg.udid, STATE)
    for host in hosts:
        try:
            ld = await asyncio.wait_for(
                create_using_tcp(host, identifier=cfg.udid, pair_record=record, autopair=False), 6)
            if ld.paired and ld.udid == cfg.udid:
                return ld
            await ld.close()
            errors.append(f"{host}: not the paired iPhone")
        except Exception as e:
            errors.append(f"{host}: {type(e).__name__}")
    raise ConnectionError("; ".join(errors))


async def works(cfg):
    cfg = replace(cfg, transport="rp")
    phone = Phone(cfg)
    try:
        await asyncio.wait_for(phone.connect(), 30)
        return phone.transport
    except Exception:
        return None
    finally:
        await phone.close()


async def repair(cfg, hosts, wait_s=90):
    path = get_home_folder() / f"{get_remote_pairing_record_filename(cfg.udid)}.plist"
    end = time.time() + wait_s
    while True:
        try:
            ld = await lockdown(cfg, hosts)
            break
        except ConnectionError as e:
            if time.time() > end:
                sys.exit(f"iPhone not reachable: {e}. Unlock it on the same Wi-Fi as this Mac, or plug it in.")
            await asyncio.sleep(1)
    if path.exists():
        backup = STATE / f"remote-pair-{int(time.time())}.plist.bak"
        with open(os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
            f.write(path.read_bytes())
    service = await RemotePairingLockdownService.create(ld)
    try:
        await asyncio.wait_for(service.connect(autopair=True), 30)
    except RemotePairingCompletedError:
        pass
    finally:
        await service.close()
    pin_host(path, service.identifier)


async def main():
    cfg = Config.load()
    transport = await works(cfg)
    if transport:
        print(f"pairing OK over {transport}")
        return
    await repair(cfg, sys.argv[1:] or [h for h in ("iPhone.local", cfg.lan_host) if h])
    transport = await works(cfg)
    if not transport:
        sys.exit("paired, but the phone still refuses the connection")
    print(f"paired again, connected over {transport}")


if __name__ == "__main__":
    asyncio.run(main())
