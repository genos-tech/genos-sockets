from collections import defaultdict
from datetime import timedelta
from flask import Flask, request, session, jsonify
from flask_socketio import join_room, leave_room, send, SocketIO
from flask_cors import CORS
from flask_jwt_extended import create_access_token, JWTManager
from request_handler import user_info, chat_group, chat_group_member, chat_group_messages

from utils.common import (
    get_utc_now_millisec_str,
    get_jst_now_millisec_str,
    extract_ts_without_msec,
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


@app.route("/api/v1/user/signin", methods=["POST"])
def api_signin():
    data = request.get_json()
    user_email = data.get("email")
    user_password = data.get("password")

    logger.info("Signing in")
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
            return (
                jsonify(
                    {
                        "token": access_token,
                        "name": user_name,
                        "email": user_email,
                        "message": "Success to sign in",
                    }
                ),
                200,
            )
    else:
        logger.error(error_msg)
        return jsonify({"message": error_msg}), 401


@app.route("/api/v1/user/signup", methods=["POST"])
def api_signup():
    logger.info("================ Register New User ================")

    data = request.get_json()
    user_name = data.get("name")
    user_email = data.get("email")
    user_password = data.get("password")

    logger.info("Registering a new user")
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
            created_at=get_jst_now_millisec_str(),
        )

        if res:
            msg = f"New user `{user_email}` is created."
            logger.info(msg)

            res, error_msg = CHAT_GROUP_OP.create_personal_chat_group(
                user_email, user_name, created_at=get_jst_now_millisec_str()
            )

            return jsonify({"name": user_name, "email": user_email, "message": msg}), 200

        else:
            logger.error(error_msg)
            return jsonify({"message": error_msg}), 401


@app.route("/api/v1/user/listAllUsers", methods=["GET"])
def api_users():
    logger.info("Extracting all users")
    return jsonify({"message": "all users list", "users": USER_INFO_OP.get_all_users()}), 200


@app.route("/api/v1/search/userAndGroup", methods=["POST"])
def api_search_list():
    logger.info("Extracting search user/group list")
    user_email = request.args.get("user_email")

    users = [
        {"type": "People", "name": u["user_name"], "email": u["user_email"]}
        for u in USER_INFO_OP.get_all_users()
    ]
    groups = [
        {"type": "Group", "name": g["chat_group_name"], "email": g["chat_group_email"]}
        for g in CHAT_GROUP_OP.get_all_chat_groups()
    ]

    search_list = users + groups

    return jsonify({"message": "all users list", "search_list": search_list}), 200


@app.route("/api/v1/chatGroup/messageHistory", methods=["GET"])
def messageHistory():
    logger.info("============== Fetching message history ==============")

    user_email = request.args.get("user_email")
    start_offset = request.args.get("start_offset")

    logger.info(f"user_email: {user_email}")
    logger.info(f"start_offset: {start_offset}")

    raw_messages = CHAT_GROUP_MESSAGES_OP.fetch_messages_by_offset(
        user_email=user_email, start_offset=start_offset
    )
    message_history_dict = {}
    ts_last_message_dict = {}
    if raw_messages:
        for raw_message in raw_messages:

            if raw_message[0] in ts_last_message_dict:
                prev_ts_last_message = ts_last_message_dict[raw_message[0]]
                ts_last_message_dict[raw_message[0]] = max(
                    str(raw_message[7]), prev_ts_last_message
                )
            else:
                ts_last_message_dict[raw_message[0]] = str(raw_message[7])

            new_message = {
                "message_id": raw_message[3],
                "content": raw_message[4],
                "sender": {
                    "user_email": raw_message[5],
                    "user_name": raw_message[6],
                    "avatar_img_path": f"/path/to/user/{raw_message[1]}.jpg",
                },
                "ts_sent": str(raw_message[7]),
            }

            if raw_message[0] in message_history_dict:
                message_history_dict[raw_message[0]]["messages"].append(new_message)
                message_history_dict[raw_message[0]]["ts_last_message"] = ts_last_message_dict[
                    raw_message[0]
                ]
            else:
                message_history_dict[raw_message[0]] = {
                    "chat_group_email": raw_message[0],
                    "chat_group_name": raw_message[1],
                    "is_dm": raw_message[2],
                    "messages": [new_message],
                    "ts_last_message": ts_last_message_dict[raw_message[0]],
                }

    message_history = list(message_history_dict.values())

    logger.info("============================================================")

    return jsonify({"message": "message history", "message_history": message_history}), 200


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
    logger.info("================ Create New Chat Group ================")

    data = request.get_json()
    user_email = data.get("user_email")
    chat_group_name = data.get("chat_group_name")
    chat_group_email = f"{chat_group_name}@weikiy.tech"

    logger.info(f"user_email: {user_email}")
    logger.info(f"chat_group_email: {chat_group_email}")

    res, error_msg = CHAT_GROUP_OP.create_new_chat_group(
        chat_group_email=chat_group_email,
        chat_group_name=chat_group_name,
        owner_email=user_email,
        created_at=get_jst_now_millisec_str(),
    )
    if res:
        msg = f"New chat group `{chat_group_email}` was created."
        logger.info(msg)

        logger.info("Register the user to chat group")
        res, msg = CHAT_GROUP_MEMBER_OP.add_user_to_chat_group(
            chat_group_email=chat_group_email,
            user_email=user_email,
            created_at=get_jst_now_millisec_str(),
        )
        logger.info(msg)

        if res:
            session["joining_cg_email"] = chat_group_email
            return (
                jsonify(
                    {
                        "message": msg,
                        "chat_group_name": chat_group_name,
                        "chat_group_email": chat_group_email,
                    }
                ),
                200,
            )
        else:
            return jsonify({"message": error_msg}), 401
    else:
        logger.error(error_msg)
        return jsonify({"message": error_msg}), 401


def acknowledge(response):
    # This function will run when the client sends an acknowledgment
    print("Acknowledgment from client:", response)


@socketio.on("message")
def message(data):
    logger.info("================ Receive Message ================")

    sender_user_name = request.args.get("user_name")
    sender_user_email = request.args.get("user_email")
    message_body = data["message"]
    dest_cg_name = data["dest_cg_name"]
    dest_cg_email = data["dest_cg_email"]
    is_dm = data["is_dm"]

    logger.info("Received message from client via socket")
    logger.info(f"Sender name: {sender_user_name}")
    logger.info(f"Sender email: {sender_user_email}")
    logger.info(f"Message: {message_body}")
    logger.info(f"Target cg_name: {dest_cg_name}")
    logger.info(f"Target cg_email: {dest_cg_email}")
    logger.info(f"{sender_user_name} said: {message_body} (sent to {dest_cg_email})")

    sent_at = get_jst_now_millisec_str()

    message_id = CHAT_GROUP_MESSAGES_OP.insert_message(
        chat_group_email=dest_cg_email,
        sender_email=sender_user_email,
        sender_name=sender_user_name,
        message_body=message_body,
        is_dm=is_dm,
        sent_at=sent_at,
    )

    logger.info("Broadcasting the following message to everyone")

    content = {
        "message_id": str(message_id),
        "chat_group_name": dest_cg_name,
        "chat_group_email": dest_cg_email,
        "is_dm": CHAT_GROUP_OP.check_is_dm_chat_group(dest_cg_email),
        "content": message_body,
        "sender": {
            "user_name": sender_user_name,
            "user_email": sender_user_email,
            "avatar_img_path": "/path/to/user/image.jpg",
            "online": True,
        },
        "ts_sent": extract_ts_without_msec(sent_at),
    }
    send(content, to=dest_cg_email, callback=acknowledge)
    logger.info(content)

    logger.info("=================================================")


@socketio.on("join")
def handle_join(data):
    logger.info("============== Joining Chat Group ==============")

    joining_cg_email = data["joining_cg_email"]
    user_email = data["user_email"]
    user_name = USER_INFO_OP.get_user_name_from_email(user_email)

    logger.info(f"Target CG Email: {joining_cg_email}")
    logger.info(f"Target user email: {user_email}")
    logger.info(f"Target user name: {user_name}")
    logger.info(f"Target room to join: {joining_cg_email}")

    join_room(joining_cg_email)

    # Register if the user joined the group for the first time
    res, error_msg = USER_INFO_OP.check_user_existence(user_email=user_email)
    if res:
        CHAT_GROUP_MEMBER_OP.add_user_to_chat_group(
            chat_group_email=joining_cg_email,
            user_email=user_email,
            created_at=get_jst_now_millisec_str(),
        )

    logger.info(f"{user_email} has joined the group `{joining_cg_email}`")

    logger.info("=================================================")


@socketio.on("leave")
def handle_leave(data):
    logger.info("============== Leaving Chat Group ==============")

    leaving_cg_email = data["leaving_cg_email"]
    user_email = data["user_email"]
    sent_at = get_jst_now_millisec_str()
    user_name = USER_INFO_OP.get_user_name_from_email(user_email)

    logger.info(f"Target CG Email: {leaving_cg_email}")
    logger.info(f"Target user_email: {user_email}")
    logger.info(f"Target user_name: {user_name}")

    content = {
        "sender": user_name,
        "message": f"{user_name} has left",  # "has left" is being used by Chat.js to check if a user leave chat group
        "sent_at": extract_ts_without_msec(sent_at),
    }

    # send(content, to=leaving_cg_email)

    # logger.info(str(content))

    leave_room(leaving_cg_email)

    logger.info(f"{user_email} has left the group `{leaving_cg_email}`")

    logger.info("=================================================")


@socketio.on("connect")
def connect():
    logger.info("============== New WS Connection ==============")

    user_name = request.args.get("user_name")
    user_email = request.args.get("user_email")

    logger.info(f"Target user_name: {user_name}")
    logger.info(f"Target user_email: {user_email}")

    if user_name not in ["", "null"]:
        session["joining_cg_email"] = user_email

        # Create group if "personal chat group" doesn't exist yet.
        res, error_msg = CHAT_GROUP_OP.create_personal_chat_group(
            chat_group_email=user_email,
            chat_group_name=user_name,
            created_at=get_jst_now_millisec_str(),
        )
        if res:
            msg = f"New chat group `{user_email}` was created."

            logger.info(msg)

            logger.info("Register the user to chat group")
            res, msg = CHAT_GROUP_MEMBER_OP.add_user_to_chat_group(
                chat_group_email=user_email,
                user_email=user_email,
                created_at=get_jst_now_millisec_str(),
            )
            logger.info(msg)
        else:
            logger.info(error_msg)

        my_chat_groups = CHAT_GROUP_MEMBER_OP.fetch_my_chat_groups(user_email)
        for g in my_chat_groups:
            join_room(g)

    logger.info("=================================================")


@socketio.on("disconnect")
def disconnect(auth):
    logger.info("============== WS Disconnected ==============")

    current_cg_email = request.args.get("current_cg_email")
    user_email = request.args.get("user_email")
    user_name = request.args.get("user_name")

    logger.info(f"Target CG Email: {current_cg_email}")
    logger.info(f"Target user_name: {user_name}")
    logger.info(f"Target user_email: {user_email}")

    logger.info("=================================================")


if __name__ == "__main__":
    socketio.run(app, debug=True, port=8889, host="0.0.0.0")
