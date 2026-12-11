# simulate_sound_bottle.py - 命令行无硬件时空声景漂流瓶仿真器（直接复用真实设备状态机 SoundBottleApp）

import argparse
import os
import sys
import tempfile
import time

SERVER_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.abspath(os.path.join(SERVER_DIR, ".."))
MP_SB_DIR = os.path.join(ROOT_DIR, "micropython", "sound_bottle")
for p in (SERVER_DIR, MP_SB_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from mqtt_lite import MQTTLiteClient
from sb_app import SoundBottleApp
from sb_audio import SoundBottleAudio
from sb_comms import SoundNetworkLink
from sb_storage import SoundBottleStorage
from sound_bottle_engine import synthesize_soundscape_wav


class _SimAudioHw:
    PLAY_END = 0
    PLAY_STOP = 1
    TTS_END = 2
    TTS_STOP = 3

    def __init__(self, storage):
        self.storage = storage
        self.cb = None
        self.rec_path = None

    def init(self, cb):
        self.cb = cb
        return True

    def set_speaker_volume(self, v):
        pass

    def tts_set_speed(self, v):
        pass

    def tts_set_volume(self, v):
        pass

    def record_start(self, path):
        self.rec_path = path
        wav_b, _, _, _ = synthesize_soundscape_wav("morning", duration_s=2.5)
        self.storage._media.write_bytes(path, wav_b)
        print(f"[SIM-AUDIO] MIC1 recording -> {path}")

    def record_stop(self):
        print(f"[SIM-AUDIO] MIC1 stopped -> {self.rec_path}")

    def tts_play(self, text):
        print(f"[SIM-TTS] {text}")
        if self.cb:
            self.cb(self.TTS_END)

    def tts_stop(self):
        pass

    def play_local(self, path, repeat=False):
        sz = self.storage.wav_size(path)
        print(f"[SIM-PLAY] Playing WAV {path} ({sz} bytes)")
        if self.cb:
            self.cb(self.PLAY_END)

    def play_stop(self):
        pass


class _SimMqttAdapter:
    def __init__(self, cid, host, port):
        self.cli = MQTTLiteClient(client_id=cid, host=host, port=port, keepalive=45)
        self._cb = None

    def set_callback(self, cb):
        self._cb = cb
        self.cli.on_message = lambda t, p: cb(t.encode("utf-8"), p)

    def connect(self):
        self.cli.connect()

    def subscribe(self, topic):
        self.cli.subscribe(topic.decode("utf-8") if isinstance(topic, bytes) else topic)

    def publish(self, topic, payload):
        self.cli.publish(topic.decode("utf-8") if isinstance(topic, bytes) else topic, payload)

    def check_msg(self):
        self.cli.poll_once(timeout=0.05)

    def ping(self):
        self.cli.ping()

    def disconnect(self):
        self.cli.stop()


def main():
    parser = argparse.ArgumentParser(description="时空声景漂流瓶设备端状态机仿真器")
    parser.add_argument("--device-id", default="sim_bottle_01")
    parser.add_argument("--cloud-host", default="127.0.0.1")
    parser.add_argument("--cloud-port", type=int, default=8095)
    parser.add_argument("--tls", action="store_true")
    parser.add_argument("--base-path", default="")
    parser.add_argument("--broker", default="127.0.0.1")
    parser.add_argument("--mqtt-port", type=int, default=1883)
    args = parser.parse_args()

    tmp_dir = tempfile.mkdtemp(prefix="sb_sim_")
    storage = SoundBottleStorage(flash_dir=tmp_dir, media_dir=tmp_dir)
    audio = SoundBottleAudio(audio_cls=lambda: _SimAudioHw(storage))
    cfg = {
        "device_id": args.device_id,
        "device_name": "命令行仿真寻宝盒",
        "cloud_host": args.cloud_host,
        "cloud_port": args.cloud_port,
        "cloud_tls": args.tls,
        "cloud_base_path": args.base_path,
        "mqtt_broker": args.broker,
        "mqtt_port": args.mqtt_port,
        "mqtt_backup_broker": "",
    }
    link = SoundNetworkLink(cfg, mqtt_factory=lambda cid, h, p: _SimMqttAdapter(cid, h, p))
    app = SoundBottleApp(cfg_override=cfg, storage=storage, audio=audio, link=link, mock_hw=True)
    link.on_cmd_cb = app.handle_command
    report = app.boot()
    print("[SIM] Boot report:", report)
    try:
        while True:
            app.step_once()
            time.sleep(0.2)
    except KeyboardInterrupt:
        print("\n[SIM] Stopped.")


if __name__ == "__main__":
    main()
