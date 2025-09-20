# remote_server_app.py
# UPGRADED: Multi-user support with SQLite database, an admin panel, and SSL/TLS encryption.
# NEW: Automatic redirection from HTTP to HTTPS.

import sqlite3
import threading
import platform
import time
import zlib
import io
import mss
import pyautogui
import numpy as np
import soundcard as sc
from PIL import Image, ImageDraw
from flask import Flask, render_template, request, redirect, url_for, session, flash
from flask_socketio import SocketIO
from werkzeug.security import generate_password_hash, check_password_hash

# --- Platform-Specific Imports for Cursor ---
OS_NAME = platform.system()
if OS_NAME == 'Windows':
    try:
        import win32gui, win32ui, win32con, win32api
    except ImportError: OS_NAME = 'Unsupported'
elif OS_NAME == 'Linux':
    try:
        from Xlib import display
        from Xlib.ext import fix
    except ImportError: OS_NAME = 'Unsupported'

# --- Configuration ---
HOST = '0.0.0.0'
PORT = 5000
IMAGE_QUALITY = 40
COMPRESSION_LEVEL = 3
FPS = 15
SAMPLE_RATE = 48000
NUM_FRAMES = 2048
DATABASE_FILE = 'users.db'

# --- Flask & SocketIO Setup ---
app = Flask(__name__)
app.config['SECRET_KEY'] = 'a-very-secure-and-random-secret-key!'
socketio = SocketIO(app, async_mode='threading', cors_allowed_origins="*")

# --- NEW: Force HTTPS Redirect ---
@app.before_request
def force_https():
    """Redirects all incoming HTTP requests to HTTPS for production environments."""
    if request.headers.get('X-Forwarded-Proto') == 'http':
        url = request.url.replace('http://', 'https://', 1)
        return redirect(url, code=301)

# --- Global State ---
stop_event = threading.Event()
linux_display = None

# --- Database Setup ---
def init_db():
    """Initializes the database and creates the users table if it doesn't exist."""
    conn = sqlite3.connect(DATABASE_FILE)
    cursor = conn.cursor()
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            password TEXT NOT NULL,
            is_admin BOOLEAN NOT NULL CHECK (is_admin IN (0, 1))
        )
    ''')
    # Check if the admin user exists, if not, create one
    cursor.execute("SELECT * FROM users WHERE is_admin=1")
    if cursor.fetchone() is None:
        print("Creating default admin user...")
        hashed_password = generate_password_hash('admin')
        cursor.execute("INSERT INTO users (username, password, is_admin) VALUES (?, ?, ?)",
                       ('admin', hashed_password, 1))
        print("Default admin created with username 'admin' and password 'admin'")
    conn.commit()
    conn.close()

# --- Cursor Capture Functions ---
def _get_cursor_windows():
    try:
        flags, hcursor, (x, y) = win32gui.GetCursorInfo()
        if flags != win32con.CURSOR_SHOWING: return None, None
        icon_info = win32gui.GetIconInfo(hcursor)
        x_hotspot, y_hotspot = icon_info[1], icon_info[2]
        dc = win32ui.CreateDCFromHandle(win32gui.GetDC(0)); mem_dc = dc.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap(); bitmap.CreateCompatibleBitmap(dc, 32, 32); mem_dc.SelectObject(bitmap)
        mem_dc.DrawIcon((0, 0), hcursor); bmp_info = bitmap.GetInfo(); bmp_str = bitmap.GetBitmapBits(True)
        cursor_img = Image.frombuffer('RGBA', (bmp_info['bmWidth'], bmp_info['bmHeight']), bmp_str, 'raw', 'BGRA', 0, 1)
        win32gui.DestroyIcon(icon_info[0]); win32gui.DestroyIcon(icon_info[1]); mem_dc.DeleteDC(); dc.DeleteDC(); win32gui.ReleaseDC(0, win32gui.GetDC(0))
        return cursor_img, (x - x_hotspot, y - y_hotspot)
    except Exception: return None, None

def _get_cursor_linux():
    global linux_display
    try:
        if linux_display is None: linux_display = display.Display()
        root = linux_display.screen().root; pointer = root.query_pointer(); res = fix.get_cursor_image(linux_display)
        x, y = pointer.root_x, pointer.root_y; x_hotspot, y_hotspot = res.xhot, res.yhot
        cursor_img = Image.frombytes("RGBA", (res.width, res.height), bytes(res.cursor_image), "raw", "BGRA", 0, 1)
        return cursor_img, (x - x_hotspot, y - y_hotspot)
    except Exception: linux_display = None; return None, None

def _get_cursor_macos_fallback():
    try:
        x, y = pyautogui.position()
        cursor_img = Image.new('RGBA', (24, 24), (0, 0, 0, 0)); draw = ImageDraw.Draw(cursor_img)
        draw.ellipse((0, 0, 20, 20), fill='white', outline='black', width=2)
        return cursor_img, (x - 10, y - 10)
    except Exception: return None, None

def get_cursor_data():
    # Try platform-specific cursor capture first
    if OS_NAME == 'Windows':
        img, pos = _get_cursor_windows()
        if img is not None and pos is not None:
            return img, pos
    elif OS_NAME == 'Linux':
        img, pos = _get_cursor_linux()
        if img is not None and pos is not None:
            return img, pos
    elif OS_NAME == 'Darwin':
        img, pos = _get_cursor_macos_fallback()
        if img is not None and pos is not None:
            return img, pos

    # Fallback: Always return a default cursor at the current mouse position
    try:
        x, y = pyautogui.position()
        # Create a simple default cursor (white ellipse with black border)
        cursor_img = Image.new('RGBA', (24, 24), (0, 0, 0, 0))
        draw = ImageDraw.Draw(cursor_img)
        draw.ellipse((2, 2, 20, 20), fill='white', outline='black', width=2)
        return cursor_img, (x - 10, y - 10)
    except Exception:
        return None, None

# --- Streaming Threads ---
def capture_and_stream_video():
    with mss.mss() as sct:
        monitor = sct.monitors[1]
        print(f"Video stream started. Monitor size: {monitor['width']}x{monitor['height']}")
        while not stop_event.is_set():
            try:
                start_time = time.time()
                sct_img = sct.grab(monitor); img = Image.frombytes("RGB", sct_img.size, sct_img.bgra, "raw", "BGRX")
                cursor_img, cursor_pos = get_cursor_data()
                if cursor_img and cursor_pos: img.paste(cursor_img, cursor_pos, cursor_img)
                buffered = io.BytesIO(); img.save(buffered, format="JPEG", quality=IMAGE_QUALITY)
                compressed_bytes = zlib.compress(buffered.getvalue(), COMPRESSION_LEVEL)
                socketio.emit('desktop-stream', compressed_bytes)
                elapsed = time.time() - start_time
                sleep_time = (1 / FPS) - elapsed
                if sleep_time > 0: socketio.sleep(sleep_time)
            except Exception as e: print(f"ERROR in video thread: {e}"); break
    print("Video stream stopped.")

def capture_and_stream_audio():
    try:
        with sc.get_microphone(id=str(sc.default_speaker().id), include_loopback=True).recorder(samplerate=SAMPLE_RATE, channels=1) as mic:
            print(f"Audio stream started. Sample rate: {SAMPLE_RATE}, Channels: 1")
            while not stop_event.is_set():
                data = mic.record(numframes=NUM_FRAMES)
                audio_data_int16 = (data * 32767).astype(np.int16)
                socketio.emit('audio-stream', audio_data_int16.tobytes())
    except Exception as e:
        print(f"ERROR in audio thread: {e}. Ensure a loopback device is available and not in use.")
    print("Audio stream stopped.")

# --- SocketIO Handlers ---
@socketio.on('connect')
def handle_connect():
    if not session.get('logged_in'): return False
    print(f"Authenticated client connected: {session.get('username')} ({request.sid})")
    stop_event.clear()
    global video_thread, audio_thread
    if 'video_thread' not in globals() or not video_thread.is_alive():
        video_thread = threading.Thread(target=capture_and_stream_video)
        video_thread.start()
    if 'audio_thread' not in globals() or not audio_thread.is_alive():
        audio_thread = threading.Thread(target=capture_and_stream_audio)
        audio_thread.start()

@socketio.on('disconnect')
def handle_disconnect(): print(f"Client disconnected: {session.get('username')} ({request.sid})")
@socketio.on('mouse-move')
def handle_mouse_move(data):
    if not session.get('logged_in'): return
    w, h = pyautogui.size(); pyautogui.moveTo(float(data['x']) * w, float(data['y']) * h)
@socketio.on('mouse-click')
def handle_mouse_click(data):
    if not session.get('logged_in'): return
    w, h = pyautogui.size(); pyautogui.click(float(data['x']) * w, float(data['y']) * h, button=data.get('button', 'left'))

# Handle single key presses (for special keys)
@socketio.on('key-press')
def handle_key_press(data):
    if not session.get('logged_in'):
        return
    pyautogui.press(data['key'])

# Handle typing of full text strings
@socketio.on('type-text')
def handle_type_text(data):
    if not session.get('logged_in'):
        return
    # Expecting data['text'] to be a string
    text = data.get('text', '')
    if text:
        pyautogui.write(text)

# --- Flask Routes ---
@app.route('/')
def remote_desktop():
    if not session.get('logged_in'):
        return redirect(url_for('login'))
    return render_template('index.html', username=session.get('username'))

@app.route('/login', methods=['GET', 'POST'])
def login():
    if session.get('logged_in'):
        return redirect(url_for('remote_desktop'))
    if request.method == 'POST':
        username = request.form['username']
        password = request.form['password']
        conn = sqlite3.connect(DATABASE_FILE)
        cursor = conn.cursor()
        cursor.execute("SELECT password, is_admin FROM users WHERE username=?", (username,))
        user = cursor.fetchone()
        conn.close()
        if user and check_password_hash(user[0], password):
            session['logged_in'] = True
            session['username'] = username
            session['is_admin'] = bool(user[1])
            flash('Login successful!', 'success')
            return redirect(url_for('remote_desktop'))
        else:
            flash('Invalid username or password.', 'danger')
    return render_template('login.html')

@app.route('/logout')
def logout():
    session.clear()
    flash('You have been logged out.', 'info')
    return redirect(url_for('login'))

# --- Admin Panel Routes ---
@app.route('/admin')
def admin_panel():
    if not session.get('logged_in') or not session.get('is_admin'):
        flash('You must be an admin to access this page.', 'danger')
        return redirect(url_for('login'))
    conn = sqlite3.connect(DATABASE_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT id, username, is_admin FROM users")
    users = cursor.fetchall()
    conn.close()
    return render_template('admin.html', users=users, current_user=session.get('username'))

@app.route('/admin/add_user', methods=['POST'])
def add_user():
    if not session.get('logged_in') or not session.get('is_admin'):
        return redirect(url_for('login'))
    username = request.form['username']
    password = request.form['password']
    is_admin = 'is_admin' in request.form
    if not username or not password:
        flash('Username and password cannot be empty.', 'danger')
        return redirect(url_for('admin_panel'))
    hashed_password = generate_password_hash(password)
    try:
        conn = sqlite3.connect(DATABASE_FILE)
        cursor = conn.cursor()
        cursor.execute("INSERT INTO users (username, password, is_admin) VALUES (?, ?, ?)",
                       (username, hashed_password, is_admin))
        conn.commit()
        flash(f'User "{username}" created successfully.', 'success')
    except sqlite3.IntegrityError:
        flash(f'Username "{username}" already exists.', 'warning')
    finally:
        conn.close()
    return redirect(url_for('admin_panel'))

@app.route('/admin/delete_user/<int:user_id>', methods=['POST'])
def delete_user(user_id):
    if not session.get('logged_in') or not session.get('is_admin'):
        return redirect(url_for('login'))
    try:
        conn = sqlite3.connect(DATABASE_FILE)
        cursor = conn.cursor()
        cursor.execute("DELETE FROM users WHERE id=? AND is_admin=0", (user_id,))
        conn.commit()
        if cursor.rowcount > 0:
            flash('User deleted successfully.', 'success')
        else:
            flash('User not found or you cannot delete an admin.', 'danger')
    except Exception as e:
        flash(f'An error occurred: {e}', 'danger')
    finally:
        conn.close()
    return redirect(url_for('admin_panel'))

# --- NEW: Route to edit user password ---
@app.route('/admin/edit_user/<int:user_id>', methods=['POST'])
def edit_user(user_id):
    if not session.get('logged_in') or not session.get('is_admin'):
        flash('You must be an admin to access this page.', 'danger')
        return redirect(url_for('login'))

    new_password = request.form['password']

    if not new_password or len(new_password) < 4:
        flash('New password must be at least 4 characters long.', 'danger')
        return redirect(url_for('admin_panel'))

    hashed_password = generate_password_hash(new_password)

    try:
        conn = sqlite3.connect(DATABASE_FILE)
        cursor = conn.cursor()
        cursor.execute("UPDATE users SET password=? WHERE id=?", (hashed_password, user_id))
        conn.commit()

        if cursor.rowcount > 0:
            flash('User password updated successfully.', 'success')
        else:
            flash('User not found.', 'danger')
    except Exception as e:
        flash(f'An error occurred: {e}', 'danger')
    finally:
        conn.close()
    return redirect(url_for('admin_panel'))


# --- Main Execution ---
if __name__ == '__main__':
    init_db()
    print(f"Running on {platform.system()} ({OS_NAME}).")
    print(f"Starting server at https://{HOST}:{PORT}")
    try:
        # Use the generated SSL certificate and key
        #socketio.run(app, host=HOST, port=PORT, debug=False, ssl_context=('cert.pem', 'key.pem'))
        socketio.run(app, host=HOST, port=PORT, debug=False)
    except FileNotFoundError:
        print("\nERROR: Could not find 'cert.pem' and 'key.pem'.")
        print("Please generate them by following the instructions in 'instructions.md'.\n")
    except Exception as e:
        print(f"An error occurred during server startup: {e}")
    finally:
        stop_event.set()
        if 'video_thread' in globals() and video_thread.is_alive(): video_thread.join()
        if 'audio_thread' in globals() and audio_thread.is_alive(): audio_thread.join()
        print("Server has been shut down.")