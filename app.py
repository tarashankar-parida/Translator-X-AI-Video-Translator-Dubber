import os
import sys
import asyncio
import subprocess
import tempfile
import shutil
import uuid
import whisper
import edge_tts
import yt_dlp
from deep_translator import GoogleTranslator
from flask import Flask, request, render_template, send_file, jsonify, send_from_directory
from werkzeug.utils import secure_filename

# ---------- Runtime configuration ----------
# For local Windows development, set FFMPEG_BIN to a folder that contains ffmpeg.exe.
# Production Docker deployments install FFmpeg directly on PATH.
ffmpeg_bin = os.getenv("FFMPEG_BIN")
if ffmpeg_bin:
    os.environ["PATH"] = ffmpeg_bin + os.pathsep + os.environ.get("PATH", "")

app = Flask(__name__)
app.config['UPLOAD_FOLDER'] = os.getenv('UPLOAD_FOLDER', 'uploads')
app.config['MAX_CONTENT_LENGTH'] = int(os.getenv('MAX_UPLOAD_MB', '200')) * 1024 * 1024
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

ALLOWED_EXTENSIONS = {'.mp4', '.mov', '.avi', '.mkv', '.webm', '.m4v'}

# ---------- Load Whisper (tiny model for speed) ----------
print("⏳ Loading Whisper tiny model (first run downloads ~39 MB)...")
model = whisper.load_model("tiny")
print("✅ Model loaded!")

# Voice mapping for edge-tts
VOICE_MAP = {
    'hi': 'hi-IN-SwaraNeural',
    'en': 'en-US-JennyNeural',
    'ja': 'ja-JP-NanamiNeural',
    'zh-CN': 'zh-CN-XiaoxiaoNeural',
    'fr': 'fr-FR-DeniseNeural',
    'de': 'de-DE-KatjaNeural',
    'es': 'es-ES-ElviraNeural',
    'ar': 'ar-SA-ZariyahNeural',
}

def get_voice(lang):
    return VOICE_MAP.get(lang, 'en-US-JennyNeural')

def validate_options(mode, target_lang):
    """Reject unsupported request options before processing expensive media work."""
    if mode not in {'subtitle', 'dub'}:
        return 'Invalid processing mode'
    if target_lang not in VOICE_MAP:
        return 'Unsupported target language'
    return None

async def generate_speech(text, voice, output_mp3):
    """Generate TTS audio file using edge-tts (async)."""
    communicate = edge_tts.Communicate(text, voice)
    await communicate.save(output_mp3)

def run_async(coro):
    """Run an async function synchronously."""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()

async def generate_all_speech(segments, translated_segments, voice, temp_dir):
    """Generate speech chunks in parallel batches."""
    tasks = []
    paths = []
    for i, seg in enumerate(segments):
        text = translated_segments[i]
        if not text.strip():
            continue
        path = os.path.join(temp_dir, f"chunk_{i:04d}.mp3")
        paths.append((seg['start'], seg['end'], path))
        tasks.append(generate_speech(text, voice, path))
    # Run in batches of 10 to avoid rate-limiting
    for i in range(0, len(tasks), 10):
        await asyncio.gather(*tasks[i:i+10])
    return paths

def mix_audio_with_delays(chunk_files, output_audio):
    """Mix audio chunks with correct start delays using a single ffmpeg filter."""
    if not chunk_files:
        return False
    chunk_files.sort(key=lambda x: x[0])  # sort by start time
    inputs = []
    filter_parts = []
    for idx, (start, end, path) in enumerate(chunk_files):
        inputs.extend(['-i', path])
        delay_ms = int(start * 1000)
        filter_parts.append(f'[{idx}:a]adelay={delay_ms}|{delay_ms}[a{idx}];')
    mix_inputs = ''.join(f'[a{i}]' for i in range(len(chunk_files)))
    filter_complex = ''.join(filter_parts) + f'{mix_inputs}amix=inputs={len(chunk_files)}:duration=longest[aout]'
    cmd = [
        'ffmpeg',
        *inputs,
        '-filter_complex', filter_complex,
        '-map', '[aout]',
        '-ac', '1',
        '-ar', '16000',
        '-b:a', '64k',
        output_audio,
        '-y'
    ]
    subprocess.run(cmd, check=True, capture_output=True)
    return True

# ---------- Core functions ----------
def process_video_subtitle(video_path, target_lang):
    """Generate subtitles (VTT) only."""
    result = model.transcribe(video_path)
    segments = result['segments']
    detected_lang = result['language']

    translator = GoogleTranslator(source='auto', target=target_lang)
    translated_segments = [translator.translate(seg['text']) for seg in segments]

    vtt_path = os.path.splitext(video_path)[0] + ".vtt"
    with open(vtt_path, 'w', encoding='utf-8') as f:
        f.write("WEBVTT\n\n")
        for i, seg in enumerate(segments):
            start = seg['start']
            end = seg['end']
            text = translated_segments[i]
            # VTT timestamp format: HH:MM:SS.mmm
            def ts(t):
                h = int(t//3600); m = int((t%3600)//60); s = int(t%60); ms = int((t%1)*1000)
                return f"{h:02}:{m:02}:{s:02}.{ms:03}"
            f.write(f"{i+1}\n{ts(start)} --> {ts(end)}\n{text.strip()}\n\n")

    return vtt_path, detected_lang, segments, translated_segments

def process_video_dub(video_path, target_lang):
    """Generate dubbed video with translated speech."""
    result = model.transcribe(video_path)
    segments = result['segments']
    detected_lang = result['language']

    translator = GoogleTranslator(source='auto', target=target_lang)
    translated_segments = [translator.translate(seg['text']) for seg in segments]

    voice = get_voice(target_lang)
    temp_dir = tempfile.mkdtemp()
    try:
        # Generate TTS chunks in parallel
        chunk_files = run_async(generate_all_speech(segments, translated_segments, voice, temp_dir))
        if not chunk_files:
            raise RuntimeError("No speech generated")

        # Mix all chunks into a single audio track
        output_audio = os.path.join(temp_dir, "dubbed_audio.mp3")
        mix_audio_with_delays(chunk_files, output_audio)

        # Replace audio in original video
        output_video = os.path.splitext(video_path)[0] + "_dubbed.mp4"
        subprocess.run([
            'ffmpeg', '-i', video_path, '-i', output_audio,
            '-c:v', 'copy', '-map', '0:v:0', '-map', '1:a:0',
            '-shortest', output_video, '-y'
        ], check=True, capture_output=True)
        return output_video, detected_lang
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

# ---------- Routes ----------
@app.route('/')
def index():
    return render_template('index.html')

@app.route('/health')
def health():
    return jsonify({'status': 'ok'})

@app.route('/uploads/<path:filename>')
def uploaded_file(filename):
    return send_from_directory(app.config['UPLOAD_FOLDER'], filename)

@app.route('/process-file', methods=['POST'])
def process_file():
    if 'video' not in request.files:
        return jsonify({'error': 'No video file'}), 400
    file = request.files['video']
    mode = request.form.get('mode', 'subtitle')
    target_lang = request.form.get('target_lang', 'hi')
    if file.filename == '':
        return jsonify({'error': 'Empty filename'}), 400

    option_error = validate_options(mode, target_lang)
    if option_error:
        return jsonify({'error': option_error}), 400

    filename = secure_filename(file.filename)
    if os.path.splitext(filename)[1].lower() not in ALLOWED_EXTENSIONS:
        return jsonify({'error': 'Unsupported video format'}), 400
    unique_id = str(uuid.uuid4())
    ext = os.path.splitext(filename)[1] or '.mp4'
    video_filename = f"{unique_id}{ext}"
    video_path = os.path.join(app.config['UPLOAD_FOLDER'], video_filename)
    file.save(video_path)

    try:
        if mode == 'subtitle':
            vtt_path, detected_lang, _, _ = process_video_subtitle(video_path, target_lang)
            return jsonify({
                'success': True,
                'mode': 'subtitle',
                'video_url': f'/uploads/{video_filename}',
                'subtitle_url': f'/uploads/{os.path.basename(vtt_path)}',
                'detected_lang': detected_lang,
                'target_lang': target_lang
            })
        else:  # dub
            dubbed_video, detected_lang = process_video_dub(video_path, target_lang)
            return jsonify({
                'success': True,
                'mode': 'dub',
                'video_url': f'/uploads/{os.path.basename(dubbed_video)}',
                'detected_lang': detected_lang,
                'target_lang': target_lang
            })
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/process-url', methods=['POST'])
def process_url():
    data = request.get_json()
    url = data.get('url', '').strip()
    mode = data.get('mode', 'subtitle')
    target_lang = data.get('target_lang', 'hi')

    if not url:
        return jsonify({'error': 'No URL provided'}), 400

    option_error = validate_options(mode, target_lang)
    if option_error:
        return jsonify({'error': option_error}), 400

    unique_id = str(uuid.uuid4())
    video_path = os.path.join(app.config['UPLOAD_FOLDER'], f"{unique_id}.mp4")

    ydl_opts = {
        'outtmpl': video_path,
        'format': 'best[ext=mp4]/best',
        'quiet': True,
        'no_warnings': True,
        'noplaylist': True,
        # Uncomment and add cookies file if needed:
        # 'cookiefile': 'cookies.txt',
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.extract_info(url, download=True)
    except Exception as e:
        return jsonify({'error': f'Download failed: {str(e)}'}), 500

    try:
        if mode == 'subtitle':
            vtt_path, detected_lang, _, _ = process_video_subtitle(video_path, target_lang)
            return jsonify({
                'success': True,
                'mode': 'subtitle',
                'video_url': f'/uploads/{os.path.basename(video_path)}',
                'subtitle_url': f'/uploads/{os.path.basename(vtt_path)}',
                'detected_lang': detected_lang,
                'target_lang': target_lang
            })
        else:
            dubbed_video, detected_lang = process_video_dub(video_path, target_lang)
            return jsonify({
                'success': True,
                'mode': 'dub',
                'video_url': f'/uploads/{os.path.basename(dubbed_video)}',
                'detected_lang': detected_lang,
                'target_lang': target_lang
            })
    except Exception as e:
        return jsonify({'error': f'Processing failed: {str(e)}'}), 500

@app.route('/download/<filename>')
def download_file(filename):
    file_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
    if not os.path.exists(file_path):
        return "File not found", 404
    return send_file(file_path, as_attachment=True)

if __name__ == '__main__':
    app.run(
        host='0.0.0.0',
        port=int(os.getenv('PORT', '5000')),
        debug=os.getenv('FLASK_DEBUG', 'false').lower() == 'true',
        threaded=True,
    )
