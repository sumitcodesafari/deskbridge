"""This computer's network addresses, for showing in the settings page."""
import logging
import re
import socket
import subprocess
import sys
import time

_cache = (0.0, [])


def _find():
    found = []
    try:    # the address used to reach the network (no data is sent)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.168.255.255", 9))
            found.append(probe.getsockname()[0])
    except OSError:
        pass
    try:
        if sys.platform == "darwin":
            text = subprocess.run(["/sbin/ifconfig"], capture_output=True, text=True,
                                  timeout=3).stdout
            found += re.findall(r"\binet (\d+\.\d+\.\d+\.\d+)", text)
        else:
            found += [item[4][0] for item in
                      socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except (OSError, subprocess.SubprocessError) as error:
        logging.getLogger("deskbridge.addresses").info("could not list addresses: %r", error)
    return [ip for ip in dict.fromkeys(found)
            if not ip.startswith(("127.", "169.254.", "0."))]


def local():
    global _cache
    if time.monotonic() - _cache[0] > 10:
        _cache = (time.monotonic(), _find())
    return _cache[1]
