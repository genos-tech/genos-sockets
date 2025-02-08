import json
from datetime import timedelta
from flask import Flask, request, session, jsonify
from flask_socketio import join_room, leave_room, send, SocketIO
from flask_cors import CORS
from flask_jwt_extended import create_access_token, JWTManager
from request_handler import user_info, chat_group, chat_group_member, chat_group_messages

from utils.common import (
    get_utc_now_str,
    get_utc_now_millisec_str,
    extract_ts_without_msec,
    extract_ts_without_date_and_seconds,
)
from utils.custom_logger import CustomLogger

logger = CustomLogger.setup_logger()

app = Flask(__name__)
app.config["SECRET_KEY"] = "secret_key_must_be_hidden"  # TODO: How to manage?
app.config["SESSION_COOKIE_NAME"] = "chat_app_cookie"
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(minutes=60)
app.config["JWT_SECRET_KEY"] = "secret_key_must_be_hidden"  # TODO: How to manage?

socketio = SocketIO(app)
socketio = SocketIO(app, cors_allowed_origins="*", manage_session=True)

jwt = JWTManager(app)

CORS(app, responses={r"/*": {"origins": "*"}}, supports_credentials=True)

USER_INFO_OP = user_info.UserInfoOperator()
CHAT_GROUP_OP = chat_group.ChatGroupOperator()
CHAT_GROUP_MEMBER_OP = chat_group_member.ChatGroupMemberOperator()
CHAT_GROUP_MESSAGES_OP = chat_group_messages.ChatGroupMessagesOperator()


@app.before_request
def make_session_permanent():
    # REF: https://msiz07-flask-docs-ja.readthedocs.io/ja/latest/config.html#PERMANENT_SESSION_LIFETIME
    session.permanent = True


@app.route("/api/v1/user/login", methods=["POST"])
def api_login():
    data = request.get_json()
    user_email = data.get("email")
    user_password = data.get("password")

    logger.info("Logging in ...")
    logger.info(f"user_email: {user_email}")

    # TODO: Must verify use using the JWT token here.
    res, error_msg = USER_INFO_OP.authorize_user(
        user_email=user_email, user_password=user_password
    )

    if res:
        session["user_email"] = user_email
        user_name = USER_INFO_OP.get_user_name_from_email(user_email)

        if user_name is None:
            return jsonify({"message": f"Not found the user for {user_email}"}), 401
        else:
            # Create JWT token
            access_token = create_access_token(identity=user_email)
            return jsonify({"token": access_token, "name": user_name}), 200
    else:
        logger.error(error_msg)
        return jsonify({"message": error_msg}), 401


@app.route("/api/v1/user/register", methods=["POST"])
def api_register():
    data = request.get_json()
    user_name = data.get("name")
    user_email = data.get("email")
    user_password = data.get("password")

    logger.info("Registering a new user...")
    logger.info(f"user_name: {user_name}")
    logger.info(f"user_email: {user_email}")

    res, error_msg = USER_INFO_OP.check_user_existence(user_email=user_email)
    if res:
        msg = f"`{user_email}` is already used. Try with different email."
        logger.info(msg)
        return jsonify({"message": msg}), 401
    else:
        logger.info("Create a new user")

        res, error_msg = USER_INFO_OP.create_user(
            user_email=user_email,
            user_password=user_password,
            user_name=user_name,
            created_at=get_utc_now_millisec_str(),
        )

        if res:
            msg = f"New user `{user_email}` is created."
            logger.info(msg)

            res, error_msg = CHAT_GROUP_OP.create_personal_chat_group(
                user_email, created_at=get_utc_now_millisec_str()
            )

            if res:
                return jsonify({"name": user_name, "email": user_email, "message": msg}), 200
            else:
                logger.error(error_msg)
                return jsonify({"message": error_msg}), 401

        else:
            logger.error(error_msg)
            return jsonify({"message": error_msg}), 401


@app.route("/api/v1/user/listAllUsers", methods=["GET"])
def api_users():
    logger.info("Extracting all users")
    return jsonify(USER_INFO_OP.get_all_users()), 200


@app.route("/api/v1/chatGroup/messageHistory", methods=["GET"])
def messageHistory():
    logger.info("Fetching message history...")

    cg_id = request.args.get("cg_id")
    start_offset = request.args.get("start_offset")

    logger.info(f"cg_id: {cg_id}")
    logger.info(f"start_offset: {start_offset}")

    raw_messages = CHAT_GROUP_MESSAGES_OP.fetch_messages_by_offset(
        chat_group_id=cg_id, start_offset=start_offset
    )
    message_history = []
    if raw_messages:
        for raw_message in raw_messages:
            message_history.append(
                {
                    "sender": raw_message[1],
                    "message": raw_message[2],
                    "sent_at": extract_ts_without_msec(str(raw_message[3])),
                }
            )

    return jsonify(message_history), 200


@app.route("/api/v1/chatGroup/myGroups", methods=["GET"])
def api_myChatGroups():
    logger.info("Extracting all chat groups")
    user_email = request.args.get("user_email")

    return jsonify(CHAT_GROUP_MEMBER_OP.fetch_my_chat_groups(user_email)), 200


@app.route("/api/v1/chatGroup/otherGroups", methods=["GET"])
def api_otherChatGroups():
    logger.info("Extracting other chat groups the user don't join yet")
    user_email = request.args.get("user_email")

    return jsonify(CHAT_GROUP_MEMBER_OP.fetch_other_chat_groups(user_email)), 200


@app.route("/api/v1/chatGroup/create", methods=["POST"])
def api_createChatGroup():
    logger.info("Creating a chat group...")

    data = request.get_json()
    user_email = data.get("user_email")
    chat_group_id = data.get("chat_group_id")

    logger.info(f"user_email: {user_email}")
    logger.info(f"chat_group_id: {chat_group_id}")

    res, error_msg = CHAT_GROUP_OP.create_new_chat_group(
        chat_group_id, owner_email=user_email, created_at=get_utc_now_millisec_str()
    )
    if res:
        msg = f"New chat group `{chat_group_id}` was created."
        logger.info(msg)

        logger.info("Register the user to chat group")
        res, msg = CHAT_GROUP_MEMBER_OP.add_user_to_chat_group(
            chat_group_id=chat_group_id,
            user_email=user_email,
            created_at=get_utc_now_millisec_str(),
        )
        logger.info(msg)

        if res:
            session["joining_cg_id"] = chat_group_id
            return jsonify({"message": msg}), 200
        else:
            return jsonify({"message": error_msg}), 401
    else:
        logger.error(error_msg)
        return jsonify({"message": error_msg}), 401


@socketio.on("message")
def message(data):

    user_name = request.args.get("user_name")
    user_email = request.args.get("user_email")
    message_body = data["message"]
    cg_id = data["cg_id"]

    logger.info("Received message from client via socket")
    logger.info(f"user_name: {user_name}")
    logger.info(f"user_email: {user_email}")
    logger.info(f"message_body: {message_body}")
    logger.info(f"cg_id: {cg_id}")

    sent_at = get_utc_now_millisec_str()

    if message_body not in [f"{user_name} has joined", f"{user_name} has left"]:
        message_id = CHAT_GROUP_MESSAGES_OP.insert_message(
            chat_group_id=cg_id,
            sender_id=user_email,
            sender_name=user_name,
            message_body=message_body,
            sent_at=sent_at,
        )

        logger.info("Broadcasting the message to everyone...")

        content = {
            "id": str(message_id),
            "message": message_body,
            "user_email": user_email,
            "timestamp": get_utc_now_str(),
            "sent_at": extract_ts_without_msec(sent_at),
            "message_id": str(message_id),
            "chat_group_id": cg_id,
            "content": message_body,
            "sender": {
                "user_name": user_name,
                "user_email": user_email,
                "avatar_img_path": "/path/to/user/image.jpg",
                "online": True,
            },
            "ts_sent": extract_ts_without_msec(sent_at),
            "unread": True,
        }
        send(content, to=cg_id)

        logger.info(f"{user_name} said: {message_body} (sent to {cg_id})")


@socketio.on("join")
def handle_join(data):
    logger.info("Joining to a chat group")

    joining_cg_id = data["joining_cg_id"]
    user_email = data["user_email"]
    sent_at = get_utc_now_millisec_str()
    user_name = USER_INFO_OP.get_user_name_from_email(user_email)

    logger.info(f"joining_cg_id: {joining_cg_id}")
    logger.info(f"user_email: {user_email}")
    logger.info(f"user_name: {user_name}")

    join_room(joining_cg_id)

    # Register if the user joined the group for the first time
    res, error_msg = USER_INFO_OP.check_user_existence(user_email=user_email)
    if res:
        CHAT_GROUP_MEMBER_OP.add_user_to_chat_group(
            chat_group_id=joining_cg_id,
            user_email=user_email,
            created_at=get_utc_now_millisec_str(),
        )
    else:
        logger.error(error_msg)

    content = {
        "id": "100000",
        "sender": user_name,
        "message": f"{user_name} has joined",
        "content": f"{user_name} has joined",
        "timestamp": get_utc_now_str(),
        "unread": True,
        "sent_at": extract_ts_without_msec(sent_at),
    }

    logger.info(str(content))

    # send(content, to=joining_cg_id)

    logger.info(f"{user_email} has joined the group `{joining_cg_id}`")


@socketio.on("leave")
def handle_leave(data):
    logger.info("Leaving to a chat group")
    logger.info(str(data))
    leaving_cg_id = data["leaving_cg_id"]
    user_email = data["user_email"]
    sent_at = get_utc_now_millisec_str()
    user_name = USER_INFO_OP.get_user_name_from_email(user_email)

    logger.info(f"leaving_cg_id: {leaving_cg_id}")
    logger.info(f"user_email: {user_email}")
    logger.info(f"user_name: {user_name}")

    content = {
        "sender": user_name,
        "message": f"{user_name} has left",  # "has left" is being used by Chat.js to check if a user leave chat group
        "sent_at": extract_ts_without_msec(sent_at),
    }

    # send(content, to=leaving_cg_id)

    logger.info(str(content))

    leave_room(leaving_cg_id)

    logger.info(f"{user_email} has left the group `{leaving_cg_id}`")


@socketio.on("connect")
def connect():
    initial_cg_id = request.args.get("initial_cg_id")
    user_name = request.args.get("user_name")
    user_email = request.args.get("user_email")

    logger.info("connected")
    logger.info(f"initial_cg_id: {initial_cg_id}")
    logger.info(f"user_name: {user_name}")
    logger.info(f"user_email: {user_email}")

    session["joining_cg_id"] = initial_cg_id

    # Create group if personal group doesn't exist
    res, error_msg = CHAT_GROUP_OP.create_new_chat_group(
        initial_cg_id, owner_email=user_email, created_at=get_utc_now_millisec_str()
    )
    if res:
        msg = f"New chat group `{initial_cg_id}` was created."
        logger.info(msg)

        logger.info("Register the user to chat group")
        res, msg = CHAT_GROUP_MEMBER_OP.add_user_to_chat_group(
            chat_group_id=initial_cg_id,
            user_email=user_email,
            created_at=get_utc_now_millisec_str(),
        )
        logger.info(msg)
    else:
        logger.info(error_msg)

    join_room(initial_cg_id)


@socketio.on("disconnect")
def disconnect(auth):

    current_cg_id = request.args.get("current_cg_id")
    user_email = request.args.get("user_email")
    user_name = request.args.get("user_name")

    # send(
    #     {
    #         "sender": user_name,
    #         "message": f"{user_email} has left the group `{current_cg_id}` (Disconnected)",
    #         "sent_at": get_utc_now_str(get_utc_now_millisec_str()),
    #     },
    #     to=current_cg_id,
    # )

    leave_room(current_cg_id)

    print("disconnected")
    logger.info(f"current_cg_id: {current_cg_id}")
    logger.info(f"user_name: {user_name}")
    logger.info(f"user_email: {user_email}")


if __name__ == "__main__":
    socketio.run(app, debug=True, port=8889, host="0.0.0.0")
