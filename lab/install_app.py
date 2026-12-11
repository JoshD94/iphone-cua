import asyncio
import sys
import time

from pymobiledevice3.services.installation_proxy import InstallationProxyService

from iphone_cua.config import Config
from iphone_cua.phone import Phone


async def main(path):
    phone = Phone(Config.load())
    t0 = time.time()
    rsd = await phone.connect()
    t1 = time.time()
    await InstallationProxyService(lockdown=rsd).install_from_local(path)
    t2 = time.time()
    ids = sys.argv[2:] or [f"{phone.cfg.bundle_prefix}.agentgate"]
    apps = await InstallationProxyService(lockdown=rsd).get_apps(bundle_identifiers=ids)
    v = {b: (a.get("CFBundleShortVersionString"), a.get("CFBundleVersion")) for b, a in apps.items()}
    print(f"transport={phone.transport} tunnel_s={t1 - t0:.1f} install_s={t2 - t1:.1f} installed={v}")
    await phone.close()


asyncio.run(main(sys.argv[1]))
