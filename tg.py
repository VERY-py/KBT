import threading
import logging
import sys
import os
import time
import asyncio
import json
import argparse
from telegram import Update
from telegram.ext import Application, MessageHandler, filters, ContextTypes
from collections import defaultdict
from telegram.error import Conflict
from flask import Flask, request, jsonify
from flask_socketio import SocketIO, emit
import secrets
from datetime import datetime
import shutil

logging.basicConfig(level=logging.ERROR)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("telegram").setLevel(logging.WARNING)
logging.getLogger("werkzeug").setLevel(logging.WARNING)

USERS_FILE = "known_users.json"
CHATS_DIR = "chat_history"
HTML_FILE = "web-int.html"

known_users = {}
message_history = defaultdict(list)
app_bot = None
running = True
loop = None
API_TOKEN = None

os.makedirs(CHATS_DIR, exist_ok=True)

def parse_arguments():
    parser = argparse.ArgumentParser(description='Telegram Bot Web Interface')
    parser.add_argument('token', help='Telegram Bot Token (from @BotFather)')
    parser.add_argument('--port', type=int, default=5000, help='Web server port (default: 5000)')
    parser.add_argument('--host', default='0.0.0.0', help='Web server host (default: 0.0.0.0)')
    parser.add_argument('--debug', action='store_true', help='Debug mode')
    return parser.parse_args()

def load_html_template():
    try:
        if not os.path.exists(HTML_FILE):
            print(f"Error: File {HTML_FILE} not found!")
            sys.exit(1)
        with open(HTML_FILE, 'r', encoding='utf-8') as f:
            return f.read()
    except Exception as e:
        print(f"Error loading HTML file: {e}")
        sys.exit(1)

web_app = Flask(__name__)
web_app.config['SECRET_KEY'] = secrets.token_hex(16)
socketio = SocketIO(web_app, cors_allowed_origins="*", async_mode='threading')

HTML_TEMPLATE = load_html_template()

def get_chat_file_path(user_id):
    return os.path.join(CHATS_DIR, f"chat_{user_id}.json")

def load_chat_history(user_id):
    file_path = get_chat_file_path(user_id)
    try:
        if os.path.exists(file_path):
            with open(file_path, 'r', encoding='utf-8') as f:
                return json.load(f)
    except (json.JSONDecodeError, IOError) as e:
        logging.error(f"Error loading chat history for {user_id}: {e}")
    return []

def save_chat_history(user_id, messages):
    file_path = get_chat_file_path(user_id)
    try:
        if os.path.exists(file_path):
            backup_path = file_path + '.backup'
            shutil.copy2(file_path, backup_path)
        with open(file_path, 'w', encoding='utf-8') as f:
            json.dump(messages, f, ensure_ascii=False, indent=2)
    except IOError as e:
        logging.error(f"Error saving chat history for {user_id}: {e}")

def load_all_chats():
    history = defaultdict(list)
    try:
        if os.path.exists(CHATS_DIR):
            for filename in os.listdir(CHATS_DIR):
                if filename.startswith('chat_') and filename.endswith('.json'):
                    try:
                        user_id = filename.replace('chat_', '').replace('.json', '')
                        file_path = os.path.join(CHATS_DIR, filename)
                        with open(file_path, 'r', encoding='utf-8') as f:
                            messages = json.load(f)
                            history[user_id] = messages
                    except (ValueError, json.JSONDecodeError) as e:
                        logging.error(f"Error loading file {filename}: {e}")
    except Exception as e:
        logging.error(f"Error loading all chats: {e}")
    return history

def load_users():
    try:
        if os.path.exists(USERS_FILE):
            with open(USERS_FILE, 'r', encoding='utf-8') as f:
                users = json.load(f)
                return {str(k): v for k, v in users.items()}
    except (json.JSONDecodeError, IOError) as e:
        logging.error(f"Error loading users from file: {e}")
    return {}

def save_users():
    try:
        with open(USERS_FILE, 'w', encoding='utf-8') as f:
            json.dump(known_users, f, ensure_ascii=False, indent=2)
    except IOError as e:
        logging.error(f"Error saving users to file: {e}")

@web_app.route('/')
def index():
    return HTML_TEMPLATE

@web_app.route('/get_initial_data')
def get_initial_data():
    messages_for_client = {}
    for uid, msgs in message_history.items():
        messages_for_client[str(uid)] = msgs
    return jsonify({
        'users': known_users,
        'messages': messages_for_client
    })

@web_app.route('/get_chat_history/<user_id>')
def get_chat_history(user_id):
    messages = message_history.get(str(user_id), [])
    return jsonify({'messages': messages})

@web_app.route('/save_chat_history', methods=['POST'])
def save_chat_history_route():
    try:
        data = request.json
        if not data:
            return jsonify({'status': 'error', 'message': 'No data provided'}), 400
        user_id = str(data['user_id'])
        messages = data['messages']
        message_history[user_id] = messages
        save_chat_history(user_id, messages)
        return jsonify({'status': 'ok'})
    except Exception as e:
        logging.error(f"Error saving chat history: {e}")
        return jsonify({'status': 'error', 'message': str(e)}), 500

@socketio.on('send_message')
def handle_send_message(data):
    try:
        user_id = str(data['user_id'])
        text = data['text']
        full_date = datetime.now().isoformat()
        current_time = datetime.now().strftime("%H:%M")
        
        if loop and loop.is_running():
            asyncio.run_coroutine_threadsafe(
                send_message_async(int(user_id), text),
                loop
            )
        
        message_history[user_id].append({
            "text": text,
            "time": current_time,
            "full_date": full_date,
            "incoming": False,
            "sender": "Вы"
        })
        
        save_chat_history(user_id, message_history[user_id])
        
        emit('message_sent', {
            'user_id': user_id,
            'text': text,
            'time': current_time,
            'full_date': full_date
        })
        
        emit('users_update', {'users': known_users}, broadcast=True)
        
    except Exception as e:
        logging.error(f"Error handling send message: {e}")
        emit('error', {'message': str(e)})

async def send_message_async(chat_id, text):
    try:
        if app_bot and app_bot.bot:
            await app_bot.bot.send_message(chat_id=chat_id, text=text)
    except Exception as e:
        logging.error(f"Error sending message: {e}")

async def handle_user_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        user = update.effective_user
        if not user:
            return

        uid = str(user.id)
        name = user.full_name or "Unknown"
        text = update.message.text or "[non-text]"

        is_new_user = uid not in known_users

        if uid not in known_users or known_users[uid] != name:
            known_users[uid] = name
            save_users()

        full_date = update.message.date.isoformat()
        msg_time = update.message.date.strftime("%H:%M")
        
        message_history[uid].append({
            "text": text,
            "time": msg_time,
            "full_date": full_date,
            "incoming": True,
            "sender": name
        })
        
        save_chat_history(uid, message_history[uid])

        socketio.emit('new_message', {
            'user_id': uid,
            'text': text,
            'time': msg_time,
            'full_date': full_date,
            'sender': name,
            'is_new_user': is_new_user
        })

        socketio.emit('users_update', {'users': known_users})

        print(f"\n[Received] {msg_time} {name} ({uid}): {text}")

    except Exception as e:
        logging.error(f"Error handling message: {e}")

async def run_bot_async():
    global app_bot, running, loop, API_TOKEN
    
    loop = asyncio.get_running_loop()
    
    while running:
        try:
            app_bot = Application.builder().token(API_TOKEN).build()
            app_bot.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_user_message))
            
            await app_bot.initialize()
            await app_bot.start()
            await app_bot.updater.start_polling(drop_pending_updates=True)
            
            print("✅ Telegram bot started successfully!")
            
            while running:
                await asyncio.sleep(1)
                
        except Conflict:
            print("\n⚠ Bot is already running elsewhere")
            print("Waiting 5 seconds...")
            await asyncio.sleep(5)
        except Exception as e:
            print(f"\n⚠ Error: {e}")
            print("Reconnecting in 5 seconds...")
            await asyncio.sleep(5)
        finally:
            try:
                if app_bot:
                    await app_bot.updater.stop()
                    await app_bot.stop()
                    await app_bot.shutdown()
            except Exception as e:
                logging.error(f"Error stopping bot: {e}")

def start_flask(host, port, debug):
    try:
        socketio.run(web_app, host=host, port=port, debug=debug, allow_unsafe_werkzeug=True)
    except Exception as e:
        logging.error(f"Error starting Flask: {e}")
        print(f"❌ Error starting web server: {e}")

def main():
    args = parse_arguments()
    
    global API_TOKEN
    API_TOKEN = args.token
    
    if not os.path.exists(HTML_FILE):
        print("❌ Critical error: web-int.html file not found!")
        print("Please create web-int.html file in the program directory.")
        sys.exit(1)
    
    global known_users, message_history
    known_users = load_users()
    message_history = load_all_chats()
    
    print("=== Telegram Bot with Web Interface ===")
    print(f"🌐 Web interface: http://{args.host if args.host != '0.0.0.0' else 'localhost'}:{args.port}")
    print("📁 Chat history saved in 'chat_history' folder")
    print("📱 Access from other devices using your IP address")
    print(f"📄 HTML template loaded from: {HTML_FILE}")
    print("=" * 40)

    flask_thread = threading.Thread(
        target=start_flask, 
        args=(args.host, args.port, args.debug), 
        daemon=True
    )
    flask_thread.start()

    try:
        asyncio.run(run_bot_async())
    except KeyboardInterrupt:
        print("\n👋 Program terminated.")
    except Exception as e:
        print(f"\n❌ Error: {e}")
    finally:
        global running
        running = False
        print("\n💾 Saving chat history...")
        for user_id, messages in message_history.items():
            save_chat_history(user_id, messages)
        save_users()
        print("✅ Done!")

if __name__ == "__main__":
    main()
