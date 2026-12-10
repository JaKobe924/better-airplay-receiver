# shairport-sync

In AirPlay 1 mode, the Better AirPlay Receiver runs a classic AirPlay build (not AirPlay 2) of
[shairport-sync](https://github.com/mikebrady/shairport-sync) 5.6.3 or newer, built with the
pipe backend and metadata support. It finds it on the system `PATH`, or at the path in the
environment variable `MA_BETTER_AIRPLAY_SHAIRPORT_SYNC`.

`shairport-sync.conf` in this directory is the configuration template of each receiver. The
latency settings of the plugin are written into it as
`general.audio_backend_latency_offset_in_seconds` and, for a fixed latency, `latencies.default`.

- **Music Assistant Docker image / Home Assistant add-on:** already ships a suitable build
  (the built-in AirPlay Receiver needs the same one).
- **macOS:** `brew install shairport-sync`
- **Linux:** your distribution's package if it is 5.6.3 or newer and not built for AirPlay 2,
  otherwise build from source:

  ```bash
  autoreconf -fi
  ./configure --with-pipe --with-metadata --with-ssl=openssl --with-soxr --sysconfdir=/etc
  make && sudo make install
  ```

`shairport-sync --version` must report 5.6.3 or newer, list `pipe` and `metadata`, and not
list `AirPlay2`.
