"""Local, bounded media transcription adapter."""
import os
import subprocess
import tempfile
from pathlib import Path


def transcribe(media):
    model = os.environ.get('WHISPER_MODEL', '')
    if not model or not Path(model).is_file():
        raise ValueError('Configure WHISPER_MODEL with a local model file first.')
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        source, wav, output = root/'input', root/'audio.wav', root/'transcript'
        source.write_bytes(media)
        try: subprocess.run([os.getenv('FFMPEG_BIN','ffmpeg'), '-nostdin','-v','error','-protocol_whitelist','file,pipe','-i',str(source),'-map','0:a:0','-t','1201','-ac','1','-ar','16000','-c:a','pcm_s16le',str(wav)], check=True, timeout=120, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except subprocess.CalledProcessError: raise ValueError('This file has no sound that can be read. It may be damaged or incomplete. Export it again as MP3, M4A or WAV and upload that.') from None
        import wave
        with wave.open(str(wav),'rb') as audio:
            if audio.getnframes() > 1200*audio.getframerate():
                raise ValueError('Recording exceeds the 20-minute limit.')
        subprocess.run([os.getenv('WHISPER_BIN','whisper-cli'),'-m',model,'-f',str(wav),'-osrt','-of',str(output),'-l','auto','-ng'],check=True,timeout=900,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        result = output.with_suffix('.srt').read_text(encoding='utf-8').strip()
        if not result: raise ValueError('No speech transcript was produced.')
        return result
