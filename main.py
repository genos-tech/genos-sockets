# REF: https://github.com/techwithtim/Python-Live-Chat-App
from datetime import timedelta, datetime, timezone
from flask import Flask, render_template, request, session, redirect, url_for, jsonify
from flask_socketio import join_room, leave_room, send, SocketIO, emit
from flask_cors import CORS
from flask_jwt_extended import create_access_token, jwt_required, JWTManager
from utils.custom_logger import logger

from request_handler import user_info, chat_group, chat_group_member, chat_group_messages

app = Flask(__name__)
app.config["SECRET_KEY"] = "secret_key_must_be_hidden"
app.config["SESSION_COOKIE_NAME"] = "chat_app_cookie"
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(minutes=60)
socketio = SocketIO(app)
CORS(app, responses={r"/*": {"origins": "*"}}, supports_credentials=True)
socketio = SocketIO(app, cors_allowed_origins="*", manage_session=True)

# Secret key for JWT
app.config["JWT_SECRET_KEY"] = "secret_key_must_be_hidden"
jwt = JWTManager(app)

USER_INFO_API = user_info.UserInfoAPI()
CHAT_GROUP_API = chat_group.ChatGroupAPI()
CHAT_GROUP_MEMBER_API = chat_group_member.ChatGroupMemberAPI()
CHAT_GROUP_MESSAGES_API = chat_group_messages.ChatGroupMessages()

ONLINE_CHAT_GROUP_STATE = {}


def get_utc_now_millisec_str():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%s")


def ts_without_msec(ts_str):
    return ts_str.split(".")[0]


def ts_without_date_and_seconds(ts_str):
    datetime_object = datetime.strptime(ts_without_msec(ts_str), "%Y-%m-%d %H:%M:%S").strftime(
        "%H:%M"
    )
    return datetime_object


@app.before_request
def make_session_permanent():
    session.permanent = True


@app.route("/api/login", methods=["POST"])
def api_login():
    data = request.get_json()
    user_email = data.get("email")
    user_password = data.get("password")

    logger("Logging in ...")
    logger(f"user_email: {user_email}")

    res, error_msg = USER_INFO_API.authorize_user(
        user_email=user_email, user_password=user_password
    )

    # Validate user
    if res:
        session["user_email"] = user_email
        logger(f'{session["user_email"]} was set in session')

        access_token = create_access_token(identity=user_email)
        user_name = USER_INFO_API.get_user_name_from_email(user_email)
        if user_name is None:
            return jsonify({"message": f"Not found user for {user_email}"}), 401
        else:
            return jsonify({"token": access_token, "name": user_name}), 200
    else:
        logger(error_msg)
        return jsonify({"message": error_msg}), 401


@app.route("/api/register", methods=["POST"])
def api_register():
    data = request.get_json()
    user_name = data.get("name")
    user_email = data.get("email")
    user_password = data.get("password")

    logger("Registering a new user...")
    logger(f"user_name: {user_name}")
    logger(f"user_email: {user_email}")

    res, error_msg = USER_INFO_API.check_user_existence(user_email=user_email)
    if res:
        msg = f"`{user_email}` is already used. Try with different email."
        logger(msg)
        return jsonify({"message": msg}), 401
    else:
        logger("Create a new user")
        res, error_msg = USER_INFO_API.create_user(
            user_email=user_email,
            user_password=user_password,
            user_name=user_name,
            created_at=get_utc_now_millisec_str(),
        )
        if res:
            msg = f"New user `{user_email}` is created."
            logger(msg)

            # Create personal chat group
            res, error_msg = CHAT_GROUP_API.create_personal_chat_group(
                user_email, created_at=get_utc_now_millisec_str()
            )

            if res:
                return jsonify({"message": msg}), 200
            else:
                logger(error_msg)
                return jsonify({"message": error_msg}), 401

        else:
            logger(error_msg)
            return jsonify({"message": error_msg}), 401


@app.route("/api/messageHistory", methods=["POST"])
def messageHistory():
    logger("Fetching message history...")

    data = request.get_json()
    cg_id = data.get("cg_id")
    start_offset = data.get("start_offset")

    logger(f"cg_id: {cg_id}")
    logger(f"start_offset: {start_offset}")

    raw_messages = CHAT_GROUP_MESSAGES_API.fetch_messages_by_offset(
        chat_group_id=cg_id, start_offset=start_offset
    )
    message_history = []
    if raw_messages:
        for raw_message in raw_messages:
            message_history.append(
                {
                    "sender": raw_message[1],
                    "message": raw_message[2],
                    "sent_at": ts_without_date_and_seconds(str(raw_message[3])),
                }
            )
    print(message_history)
    return jsonify(message_history), 200


@app.route("/api/users", methods=["GET"])
def api_users():
    logger("Extracting all users")
    return jsonify(USER_INFO_API.get_all_users()), 200


@app.route("/api/myChatGroups", methods=["GET"])
def api_myChatGroups():
    logger("Extracting all chat groups")
    user_email = request.args.get("user_email")

    return jsonify(CHAT_GROUP_MEMBER_API.fetch_my_chat_groups(user_email)), 200


@app.route("/api/otherChatGroups", methods=["GET"])
def api_otherChatGroups():
    logger("Extracting other chat groups the user don't join yet")
    user_email = request.args.get("user_email")

    return jsonify(CHAT_GROUP_MEMBER_API.fetch_other_chat_groups(user_email)), 200


@app.route("/api/createChatGroup", methods=["POST"])
def api_createChatGroup():
    logger("Creating a chat group...")

    data = request.get_json()
    user_email = data.get("user_email")
    chat_group_id = data.get("chat_group_id")

    logger(f"user_email: {user_email}")
    logger(f"chat_group_id: {chat_group_id}")

    res, error_msg = CHAT_GROUP_API.create_new_chat_group(
        chat_group_id, owner_email=user_email, created_at=get_utc_now_millisec_str()
    )
    if res:
        msg = f"New chat group `{chat_group_id}` was created."
        logger(msg)

        logger("Register the user to chat group")
        res, msg = CHAT_GROUP_MEMBER_API.add_user_to_chat_group(
            chat_group_id=chat_group_id,
            user_email=user_email,
            created_at=get_utc_now_millisec_str(),
        )
        logger(msg)

        if res:
            ONLINE_CHAT_GROUP_STATE[chat_group_id] = {"members": 0}
            session["joining_cg_id"] = chat_group_id
            return jsonify({"message": msg}), 200
        else:
            return jsonify({"message": error_msg}), 401
    else:
        logger(error_msg)
        return jsonify({"message": error_msg}), 401


@socketio.on("message")
def message(data):

    user_name = request.args.get("user_name")
    user_email = request.args.get("user_email")
    message_body = data["message"]
    cg_id = data["cg_id"]

    logger("Received message from client via socket")
    logger(f"user_name: {user_name}")
    logger(f"user_email: {user_email}")
    logger(f"message_body: {message_body}")
    logger(f"cg_id: {cg_id}")

    sent_at = get_utc_now_millisec_str()

    if message_body not in [f"{user_name} has joined", f"{user_name} has left"]:
        CHAT_GROUP_MESSAGES_API.insert_message(
            chat_group_id=cg_id,
            sender_id=user_email,
            sender_name=user_name,
            message_body=message_body,
            sent_at=sent_at,
        )

    logger("Broadcasting the message to everyone...")

    content = {
        "sender": user_name,
        "message": message_body,
        "sent_at": ts_without_date_and_seconds(sent_at),
    }
    send(content, to=cg_id)

    logger(f"{user_name} said: {message_body} (sent to {cg_id})")


@socketio.on("join")
def handle_join(data):
    logger("Joining to a chat group")

    joining_cg_id = data["joining_cg_id"]
    user_email = data["user_email"]
    sent_at = get_utc_now_millisec_str()
    user_name = USER_INFO_API.get_user_name_from_email(user_email)

    logger(f"joining_cg_id: {joining_cg_id}")
    logger(f"user_email: {user_email}")
    logger(f"user_name: {user_name}")

    join_room(joining_cg_id)

    # Register if the user joined the group for the first time
    res, error_msg = USER_INFO_API.check_user_existence(user_email=user_email)
    if res:
        CHAT_GROUP_MEMBER_API.add_user_to_chat_group(
            chat_group_id=joining_cg_id,
            user_email=user_email,
            created_at=get_utc_now_millisec_str(),
        )
    else:
        logger(error_msg)

    if joining_cg_id in ONLINE_CHAT_GROUP_STATE:
        ONLINE_CHAT_GROUP_STATE[joining_cg_id]["members"] += 1
    else:
        ONLINE_CHAT_GROUP_STATE[joining_cg_id] = {"members": 0}

    content = {
        "sender": user_name,
        "message": f"{user_name} has joined",
        "sent_at": ts_without_date_and_seconds(sent_at),
    }

    logger(str(content))

    send(content, to=joining_cg_id)

    logger(f"{user_email} has joined the group `{joining_cg_id}`")


@socketio.on("leave")
def handle_leave(data):
    logger("Leaving to a chat group")
    logger(str(data))
    leaving_cg_id = data["leaving_cg_id"]
    user_email = data["user_email"]
    sent_at = get_utc_now_millisec_str()
    user_name = USER_INFO_API.get_user_name_from_email(user_email)

    logger(f"leaving_cg_id: {leaving_cg_id}")
    logger(f"user_email: {user_email}")
    logger(f"user_name: {user_name}")

    content = {
        "sender": user_name,
        "message": f"{user_name} has left",  # "has left" is being used by Chat.js to check if a user leave chat group
        "sent_at": ts_without_date_and_seconds(sent_at),
    }

    send(content, to=leaving_cg_id)

    logger(str(content))

    leave_room(leaving_cg_id)

    logger(f"{user_email} has left the group `{leaving_cg_id}`")


@socketio.on("connect")
def connect():
    initial_cg_id = request.args.get("initial_cg_id")
    user_name = request.args.get("user_name")
    user_email = request.args.get("user_email")

    logger("connected")
    logger(f"initial_cg_id: {initial_cg_id}")
    logger(f"user_name: {user_name}")
    logger(f"user_email: {user_email}")


@socketio.on("disconnect")
def disconnect(auth):
    global ONLINE_CHAT_GROUP_STATE

    current_cg_id = request.args.get("current_cg_id")
    user_email = request.args.get("user_email")
    user_name = request.args.get("user_name")

    if current_cg_id in ONLINE_CHAT_GROUP_STATE:
        ONLINE_CHAT_GROUP_STATE[current_cg_id]["members"] -= 1
        if ONLINE_CHAT_GROUP_STATE[current_cg_id]["members"] <= 0:
            ONLINE_CHAT_GROUP_STATE.pop(current_cg_id)

    send(
        {
            "sender": user_name,
            "message": f"{user_email} has left the group `{current_cg_id}` (Disconnected)",
            "sent_at": ts_without_date_and_seconds(get_utc_now_millisec_str()),
        },
        to=current_cg_id,
    )

    leave_room(current_cg_id)

    print("disconnected")
    logger(f"current_cg_id: {current_cg_id}")
    logger(f"user_name: {user_name}")
    logger(f"user_email: {user_email}")


if __name__ == "__main__":
    socketio.run(app, debug=True, port=8888, host="0.0.0.0")
