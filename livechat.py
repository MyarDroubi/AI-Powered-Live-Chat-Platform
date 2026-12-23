import eventlet
eventlet.monkey_patch()
from flask import Flask, render_template, request, session, redirect, url_for, flash
from flask_socketio import join_room, send, SocketIO
import random
import json
import os
from string import ascii_uppercase
import requests
from dotenv import dotenv_values
import sqlite3
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import timedelta
from collections import deque
from contextlib import closing

app_fil = os.path.dirname(os.path.abspath(__file__))

app = Flask(__name__)
app.permanent_session_lifetime = timedelta(days=30)
socketio = SocketIO(app,async_mode="eventlet")

ENV_FILE = os.path.join(app_fil, ".env")
app.config["SECRET_KEY"] = (
    os.getenv("FLASK_SECRET_KEY")
    or dotenv_values(ENV_FILE).get("FLASK_SECRET_KEY")
    or os.urandom(32)
)

BOT_NAME = "Alex"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"

DATABASE = os.path.join(app_fil, "users.databas")

def hamta_databas():
    conn = sqlite3.connect(DATABASE)
    conn.row_factory = sqlite3.Row
    return conn

def databas_inneholl():
    with closing(hamta_databas()) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL COLLATE NOCASE,
                email TEXT UNIQUE NOT NULL,
                password TEXT NOT NULL
            )
        """)

        # Behåll gamla konton utan att visa e-postadressen i chatten.
        columns = db.execute("PRAGMA table_info(users)").fetchall()
        if not any(column["name"] == "username" for column in columns):
            db.execute("ALTER TABLE users ADD COLUMN username TEXT COLLATE NOCASE")
            db.execute("UPDATE users SET username = 'Member' || id")

        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS usernames ON users(username COLLATE NOCASE)")
        db.commit()


databas_inneholl()


rooms = {}
# Håll reda på vilka anslutningar som är inloggade utan att spara dem i rooms.json.
room_users = {}
bot_history = {}
pending_removals = {}
RECONNECT_SECONDS = 30
filerooms = os.path.join(app_fil, "rooms.json")

def Spara_room():
    with open(filerooms, "w") as f:
        json.dump(rooms, f)

def Skapa_kod(length):
    while True:
        room_kod = "".join(random.choice(ascii_uppercase) for _ in range(length))
        if room_kod not in rooms:
            return room_kod

def ask_groq(message, history=()):
    # Läs nyckeln från servern eller den lokala .env-filen.
    api_key = os.getenv("GROQ_API_KEY") or dotenv_values(ENV_FILE).get("GROQ_API_KEY")
    if not api_key:
        return "The chatbot is not configured yet."

    instructions = (
        f"You are {BOT_NAME}, the AI assistant on Livechat. "
        "You have already greeted the user. Answer directly without repeating "
        "your greeting or introduction. Give your name only when asked. "
        "Use the conversation to understand follow-up questions. "
        "Avoid generic offers of help at the end of each reply."
    )
    messages = [{"role": "system", "content": instructions}]
    messages.extend(history)
    messages.append({"role": "user", "content": message})

    try:
        response = requests.post(
            GROQ_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": "openai/gpt-oss-20b",
                "messages": messages,
                "reasoning_effort": "low",
                "include_reasoning": False,
                "max_completion_tokens": 1024,
            },
            timeout=(5, 20),
        )
        if response.status_code == 429:
            return "The chatbot has reached its usage limit. Please try again later."
        response.raise_for_status()
        answer = response.json()["choices"][0]["message"]["content"]
        if isinstance(answer, str) and answer.strip():
            return answer.strip()
    except requests.RequestException as error:
        status = error.response.status_code if error.response is not None else "connection error"
        app.logger.warning("Groq request failed: %s", status)
    except (KeyError, IndexError, TypeError):
        app.logger.warning("Unexpected response from Groq")

    return "I'm having trouble responding right now."


def connect_AI(room, user_message=None, returning=False):
    chat = rooms.get(room)
    users = room_users.get(room, {})
    if not chat or len(users) != 1 or not any(users.values()):
        return

    # Alex minns bara de senaste tio meddelandena i en enskild konversation.
    history = bot_history.setdefault(room, deque(maxlen=10))
    if returning:
        answer = "I'm back!"
    elif user_message is None:
        if chat["messages"]:
            return
        answer = f"Hi, I'm {BOT_NAME}, your AI assistant. What would you like to talk about?"
    elif user_message.strip():
        answer = ask_groq(user_message, history)
    else:
        return

    # Någon kan ha kommit in eller lämnat rummet medan vi väntade.
    if bot_history.get(room) is not history or rooms.get(room) is not chat or chat["members"] != 1:
        return

    if user_message:
        history.append({"role": "user", "content": user_message})
    history.append({"role": "assistant", "content": answer})
    content = {"name": BOT_NAME, "message": answer}
    send(content, to=room)
    chat["messages"].append(content)


@app.route('/om_oss')
def om_oss():
    return render_template('om_oss.html')


@app.route("/")
@app.route("/index")
def index():
    return render_template("Index.html")


def login_destination():
    # Gå bara tillbaka till sidor i vår egen app.
    page = request.args.get("next")
    if page in ("livechatt", "om_oss", "room"):
        return page
    return "index"


@app.route("/login", methods=["GET", "POST"])
def inloggning():
    next_page = login_destination()
    if request.method == "POST":
        email = request.form.get("email", "").strip()
        password = request.form.get("password", "")

        with closing(hamta_databas()) as db:
            user = db.execute("SELECT * FROM users WHERE email = ? COLLATE NOCASE", (email,)).fetchone()

        if user and check_password_hash(user["password"], password):
            room_code = session.get("room")
            session.clear()
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            session.permanent = "remember" in request.form
            if next_page == "room" and room_code in rooms:
                session["room"] = room_code
                session["name"] = user["username"]
                session["subject"] = rooms[room_code]["subject"]
            return redirect(url_for(next_page))

        flash("Incorrect email or password.", "error")

    return render_template("Inloggning.html", next_page=next_page)


@app.route("/signup", methods=["GET", "POST"])
def signup():
    next_page = login_destination()
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not username or len(username) > 24 or username.casefold() == BOT_NAME.casefold():
            flash("Choose a username up to 24 characters. Alex is reserved for the bot.", "error")
        elif not email or "@" not in email or not password:
            flash("Enter an email address and password.", "error")
        elif password != request.form.get("confirm_password"):
            flash("The passwords do not match.", "error")
        else:
            with closing(hamta_databas()) as db:
                try:
                    db.execute(
                        "INSERT INTO users (username, email, password) VALUES (?, ?, ?)",
                        (username, email, generate_password_hash(password))
                    )
                    db.commit()
                except sqlite3.IntegrityError:
                    flash("That username or email is already in use.", "error")
                else:
                    flash("Account created. Log in to continue.", "success")
                    return redirect(url_for("inloggning", next=next_page))

    return render_template("signup.html", next_page=next_page)


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


def schedule_room_removal(room, history=None):
    # Ge användaren 30 sekunder att ansluta eller ladda om sidan.
    pending = {"user_id": session.get("user_id"), "history": history}
    pending_removals[room] = pending
    socketio.start_background_task(remove_empty_room, room, pending)


def remove_empty_room(room, pending):
    socketio.sleep(RECONNECT_SECONDS)
    # En äldre timer får inte ta bort rummet efter en ny frånkoppling.
    if pending_removals.get(room) is pending and rooms[room]["members"] == 0:
        del pending_removals[room]
        del rooms[room]
        Spara_room()


@socketio.on("disconnect")
def disconnect_anvandare(reason=None):
    room = session.get("room")
    users = room_users.get(room, {})
    if request.sid not in users:
        return

    del users[request.sid]
    rooms[room]["members"] = len(users)
    history = bot_history.pop(room, None)
    if not users:
        del room_users[room]
        schedule_room_removal(room, history)
        socketio.emit("rooms_updated")
    else:
        send({"name": session.get("name"), "message": "has left the room"}, to=room)
        connect_AI(room, returning=True)


@app.route("/livechatt", methods=["POST", "GET"])
def livechatt():
    username = session.get("username")
    name = username or request.form.get("name", "").strip()
    code = request.form.get("code", "").strip().upper()
    subject = request.form.get("subject", "").strip()
    error = None

    if request.method == "POST":
        if "create" in request.form and not username:
            return redirect(url_for("inloggning", next="livechatt"))

        if not name or len(name) > 24:
            error = "Enter a display name up to 24 characters."
        elif "create" in request.form:
            if not subject:
                error = "Enter a room subject."
            else:
                code = Skapa_kod(4)
                rooms[code] = {"members": 0, "messages": [], "subject": subject, "creator": username}
                schedule_room_removal(code)
                Spara_room()
        elif "join" not in request.form or code not in rooms or code in pending_removals:
            error = "Room does not exist."

        if not error:
            session["room"] = code
            session["name"] = username or f"{name} (guest)"
            session["subject"] = rooms[code]["subject"]
            return redirect(url_for("room"))

    active_rooms = {key: chat for key, chat in rooms.items() if key not in pending_removals}
    return render_template("livechatt.html", rooms=active_rooms, name=name, room_kod=code,
                           subject=subject, error=error)


#Vi har skapatroom.html delen för att chatta med AI eller person
@app.route("/room")
def room():
    room = session.get("room") 
    name = session.get("name")
    subject = session.get("subject")
    if room not in rooms:
        return redirect(url_for("livechatt"))
    return render_template("room.html", room_kod=room, messages=rooms[room]["messages"], name=name, subject=subject)

#tar emot och sköter meddelande i rummet
@socketio.on("message")
def message(data):
    room = session.get("room")
    name = session.get("name")
    subject = session.get("subject")
    if room in rooms:
        content = {"name": name, "subject": subject, "message": data["data"]}
        send(content, to=room)
        rooms[room]["messages"].append(content)
        connect_AI(room, user_message=data["data"])

#Jag har skapat det här funktionen för användaren ska ansluta till rätt rum
@socketio.on("connect")
def connect(auth):
    room = session.get("room")
    name = session.get("name")
    if auth and auth.get("lobby"):
        session.pop("room", None)
        return

    if room in rooms:
        pending = pending_removals.pop(room, None)
        if pending and pending["user_id"] == session.get("user_id") and pending["history"]:
            bot_history[room] = pending["history"]
        else:
            bot_history.pop(room, None)
        join_room(room)
        users = room_users.setdefault(room, {})
        users[request.sid] = bool(session.get("user_id"))
        rooms[room]["members"] = len(users)
        send({"name": name, "message": "has entered the room"}, to=room)
        if rooms[room]["members"] == 1:
            socketio.emit("rooms_updated")
        connect_AI(room)

#Här vi startar hela appen/webbsida med eventlet som asynkront körsystem
if __name__ == "__main__":
    socketio.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
