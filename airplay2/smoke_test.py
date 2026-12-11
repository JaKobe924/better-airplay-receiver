"""
Smoke test of the AirPlay 2 bundle inside the Music Assistant image.

Starts NQPTP and one shairport-sync (AirPlay 2) receiver configured the way the plugin
does it, and checks that the receiver hands over both of its mDNS services (_raop and
_airplay) through the metadata pipe and keeps running.

    python3 smoke_test.py <bundle folder> <config template>
"""

from __future__ import annotations

import base64
import importlib.util
import os
import re
import subprocess
import sys
import tempfile
import time

BUNDLE, TEMPLATE = sys.argv[1], sys.argv[2]
SHAIRPORT = os.path.join(BUNDLE, "bin", "shairport-sync")
NQPTP = os.path.join(BUNDLE, "bin", "nqptp")


def fail(message: str) -> None:
    print(f"FAIL: {message}")
    sys.exit(1)


version = subprocess.run([SHAIRPORT, "--version"], capture_output=True, text=True, check=False)
print("shairport-sync --version:", version.stdout.strip(), version.stderr.strip())
capabilities = set(version.stdout.strip().split("-"))
for needed in ("AirPlay2", "pipe", "metadata"):
    if needed not in capabilities:
        fail(f"build lacks {needed}")

work = tempfile.mkdtemp()
audio_pipe = os.path.join(work, "audio")
meta_pipe = os.path.join(work, "meta")
os.mkfifo(audio_pipe)
os.mkfifo(meta_pipe)
remote_pipe = os.path.join(work, "remote")
os.mkfifo(remote_pipe)

_spec = importlib.util.spec_from_file_location(
    "plugin_shairport", os.path.join(os.path.dirname(TEMPLATE), "..", "shairport.py")
)
assert _spec and _spec.loader
_plugin_config = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _plugin_config
_spec.loader.exec_module(_plugin_config)

with open(TEMPLATE, encoding="utf-8") as file:
    config = file.read()
for key, value in {
    "{AIRPLAY_NAME}": "Smoke Test",
    "{PORT}": "7123",
    "{METADATA_PIPE}": meta_pipe,
    "{AUDIO_PIPE}": audio_pipe,
    "{DEFAULT_VOLUME}": "-10.0",
    "{LATENCY_OFFSET}": "0.000",
    "{ACTIVE_STATE_TIMEOUT}": "10.0",
    "{LATENCIES_BLOCK}": "",
    "{PIPE_FORMAT_BLOCK}": '\toutput_format = "S32_LE";\n\toutput_rate = 48000;\n',
    "{REMOTE_PIPE_LINE}": f'\tremote_pipe_name = "{remote_pipe}";\n',
    # the real diagnostics block of the plugin: shairport-sync must accept it
    "{DIAGNOSTICS_BLOCK}": _plugin_config.DIAGNOSTICS_CONFIG_BLOCK,
}.items():
    config = config.replace(key, value)
if leftover := re.findall(r"\{[A-Z_]+\}", config):
    fail(f"placeholders left in the configuration: {leftover}")
config_file = os.path.join(work, "shairport-sync.conf")
with open(config_file, "w", encoding="utf-8") as file:
    file.write(config)
print(config)

nqptp = subprocess.Popen([NQPTP], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
time.sleep(1)
if nqptp.poll() is not None:
    fail(f"nqptp exited: {nqptp.stdout.read() if nqptp.stdout else ''}")
print("nqptp running")

# open the metadata FIFO before the receiver starts, as the plugin does
meta_fd = os.open(meta_pipe, os.O_RDWR | os.O_NONBLOCK)
# keep a reader on the audio FIFO so the pipe backend can open it
audio_fd = os.open(audio_pipe, os.O_RDWR | os.O_NONBLOCK)
shairport = subprocess.Popen(
    [SHAIRPORT, "--configfile", config_file, "-v"],
    stdout=subprocess.PIPE,
    stderr=subprocess.STDOUT,
    text=True,
)

buffer = ""
services: dict[str, str] = {}
deadline = time.time() + 15
while time.time() < deadline and len(services) < 2:
    if shairport.poll() is not None:
        break
    try:
        buffer += os.read(meta_fd, 65536).decode("utf-8", "ignore")
    except BlockingIOError:
        time.sleep(0.2)
        continue
    for item in re.findall(r"<item>.*?</item>", buffer, re.S):
        if "<code>73767267</code>" not in item:  # svrg
            continue
        data = re.search(r'<data encoding="base64">\s*([^<]+)</data>', item)
        if not data:
            continue
        payload = base64.b64decode(data.group(1)).decode()
        service = re.search(r"^service=(.+)$", payload, re.M)
        if service:
            services[service.group(1)] = payload

# commands without a session are taken and ignored, and must not stop the receiver
with open(remote_pipe, "w", encoding="ascii") as remote:
    remote.write("pause\nvolume 40\nnonsense\n")
time.sleep(2)
alive = shairport.poll() is None
shairport.terminate()
nqptp.terminate()
try:
    output = shairport.communicate(timeout=10)[0]
    stopped = True
except subprocess.TimeoutExpired:
    # a receiver that does not stop on SIGTERM hangs MA's restarts: show where it stuck
    shairport.kill()
    output = shairport.communicate()[0]
    stopped = False
print("---- shairport-sync output ----")
print(output[-6000:])
print("---- services handed over ----")
for service_type, payload in services.items():
    print(service_type)
    print(payload)
if not alive:
    fail("shairport-sync exited")
if not stopped:
    fail("shairport-sync did not stop on SIGTERM")
if "remote pipe: listening" not in output:
    fail("the remote pipe was not opened")
if 'unknown command "nonsense"' not in output:
    fail("the remote pipe did not read the commands")
for wanted in ("_raop._tcp", "_airplay._tcp"):
    if wanted not in services:
        fail(f"no {wanted} service was handed over")
print("OK")
