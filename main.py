import traceback
from operator import itemgetter
from datetime import timedelta
from flask import Flask, request, session, jsonify
from flask_socketio import join_room, leave_room, send, SocketIO, emit
from flask_cors import CORS
from flask_jwt_extended import create_access_token, JWTManager
from request_handler import (
    user_info,
    chat_group,
    chat_group_member,
    chat_group_messages,
    chat_group_thread_messages,
    direct_message,
    direct_message_messages,
    direct_message_thread_messages,
)
from utils.common import (
    get_jst_now_millisec_str,
    extract_ts_without_msec,
)
from utils.custom_logger import CustomLogger
from utils.djnago_backend_api import BASEURL, http_request_with_token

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
CHAT_GROUP_THREAD_MESSAGES_OP = chat_group_thread_messages.ChatGroupThreadOperator()
DIRECT_MESSAGE_OP = direct_message.DMOperator()
DIRECT_MESSAGE_MESSAGES_OP = direct_message_messages.DMMessageOperator()
DIRECT_MESSAGE_THREAD_MESSAGES_OP = direct_message_thread_messages.DMThreadOperator()


@app.before_request
def make_session_permanent():
    # REF: https://msiz07-flask-docs-ja.readthedocs.io/ja/latest/config.html#PERMANENT_SESSION_LIFETIME
    session.permanent = True


@app.route("/api/v1/user/signin/", methods=["POST"])
def api_signin():
    logger.info("================ Signing in ================")

    data = request.get_json()
    user_email = data.get("email")
    user_password = data.get("password")

    logger.info("Signing in")
    logger.info(f"user_email: {user_email}")

    # TODO: Must verify use using the JWT token here.
    res, msg = USER_INFO_OP.authorize_user(user_email=user_email, user_password=user_password)

    if res:
        session["userEmail"] = user_email
        user_name, msg = USER_INFO_OP.get_user_name_from_email(user_email)

        if user_name is None or user_name == "":
            return jsonify({"message": f"Not found the user for {user_email}"}), 401
        else:
            # Create JWT token
            access_token = create_access_token(identity=user_email)
            return (
                jsonify(
                    {
                        "access": access_token,
                        "username": user_name,
                        "email": user_email,
                        "message": "Success to sign in",
                    }
                ),
                200,
            )
    else:
        logger.error(msg)
        return jsonify({"message": msg}), 401


@app.route("/api/v1/user/signup/", methods=["POST"])
def api_signup():
    logger.info("================ Register New User ================")

    data = request.get_json()
    user_name = data.get("username")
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

            try:
                # Create an initial DM chat for myself
                res, msg = DIRECT_MESSAGE_OP.create_new_dm(
                    user_1_email=user_email,
                    user_2_email=user_email,
                    created_at=get_jst_now_millisec_str(),
                )

                logger.info("Done for an initial personal DM creation")

                # Create an initial DM chat with weikiy
                res, msg = DIRECT_MESSAGE_OP.create_new_dm(
                    user_1_email=user_email,
                    user_2_email="hello.weikiy@weikiy.tech",
                    created_at=get_jst_now_millisec_str(),
                )

                logger.info("Done for an initial DM with weikiy")

                # insert initial dm message from myself&weikiy to myself
                res, msg = DIRECT_MESSAGE_MESSAGES_OP.insert_dm_message(
                    sender_email=user_email,
                    receiver_email=user_email,
                    message_body="This is my personal DM",
                    sent_at=get_jst_now_millisec_str(),
                )

                res, msg = DIRECT_MESSAGE_MESSAGES_OP.insert_dm_message(
                    sender_email="hello.weikiy@weikiy.tech",
                    receiver_email=user_email,
                    message_body="Welcome to Weikiy",
                    sent_at=get_jst_now_millisec_str(),
                )

                logger.info("Done for initial DM message from weikiy to the new user")

                return jsonify({"name": user_name, "email": user_email, "message": msg}), 200

            except Exception as e:
                return logger.error(f"User sign-up initialization failed: {e}"), 401

        else:
            logger.error(error_msg)
            return jsonify({"message": error_msg}), 401


@app.route("/api/v1/search/teamMembersAndGroups/", methods=["POST"])
def api_search_list():
    logger.info("Extracting search user/group list")

    users = [
        {"type": "People", "name": u["userName"], "email": u["userEmail"]}
        for u in USER_INFO_OP.get_all_users()[0]
    ]
    groups = [
        {"type": "Group", "name": g["chatName"], "email": g["chatEmail"]}
        for g in CHAT_GROUP_OP.get_all_chat_groups()[0]
    ]

    search_list = users + groups

    return jsonify({"message": "all users list", "searchList": search_list}), 200


@app.route("/api/v1/dm/getHistory/", methods=["GET"])
def DMMessageHistory():
    logger.info("============== Fetching DM message history ==============")

    user_email = request.args.get("user_email")
    dm_email = request.args.get("dmEmail", "all")

    logger.info(f"user_email: {user_email}")
    logger.info(f"dm_email: {dm_email}")

    if dm_email == "all":
        logger.info("Load my all DM message history")
        raw_messages, msg = DIRECT_MESSAGE_MESSAGES_OP.fetch_dm_messages(user_email=user_email)
    else:
        logger.info("Load specific DM message history")
        raw_messages, msg = DIRECT_MESSAGE_MESSAGES_OP.fetch_specific_dm_messages(
            user_email=user_email, dm_email=dm_email
        )

    message_history_dict = {}
    last_message_dict = {}
    ts_last_message_dict = {}
    if raw_messages:
        for raw_message in raw_messages:

            sender_email = str(raw_message[0])
            sender_name = str(raw_message[1])
            receiver_email = str(raw_message[2])
            receiver_name = str(raw_message[3])
            message_id = str(raw_message[4])
            content = str(raw_message[5])
            num_of_replies = str(raw_message[6])
            ts_sent = str(raw_message[7])

            # In DM, chat_group_email will be partner's email
            if sender_email == user_email:
                chat_group_email = receiver_email
                chat_group_name = receiver_name
            else:
                chat_group_email = sender_email
                chat_group_name = sender_name

            new_message = {
                "messageIdWithChatEmail": f"{chat_group_email}-{message_id}",
                "messageId": message_id,
                "chatEmail": chat_group_email,
                "content": content,
                "sender": {
                    "userName": sender_name,
                    "userEmail": sender_email,
                    "avatarImgPath": f"/path/to/user/{chat_group_email}.jpg",
                },
                "numReplies": num_of_replies,
                "tsSent": ts_sent,
            }

            if chat_group_email in ts_last_message_dict:
                prev_ts_last_message = ts_last_message_dict[chat_group_email]
                if ts_sent > prev_ts_last_message:
                    last_message_dict[chat_group_email] = new_message
                    ts_last_message_dict[chat_group_email] = ts_sent
            else:
                last_message_dict[chat_group_email] = new_message
                ts_last_message_dict[chat_group_email] = ts_sent

            if chat_group_email in message_history_dict:
                message_history_dict[chat_group_email]["messages"].append(new_message)
                message_history_dict[chat_group_email]["latestMessage"] = last_message_dict[
                    chat_group_email
                ]
                message_history_dict[chat_group_email]["TSLastMessage"] = ts_last_message_dict[
                    chat_group_email
                ]
            else:
                message_history_dict[chat_group_email] = {
                    "chatName": chat_group_name,
                    "chatEmail": chat_group_email,
                    "messages": [new_message],
                    "latestMessage": last_message_dict[chat_group_email],
                    "TSLastMessage": ts_last_message_dict[chat_group_email],
                }

    message_history = list(message_history_dict.values())

    logger.info("============================================================")

    return jsonify({"message": "message history", "messageHistory": message_history}), 200


@app.route("/api/v1/gm/getHistory/", methods=["GET"])
def GMMessageHistory():
    logger.info("============== Fetching GM message history ==============")

    user_email = request.args.get("user_email")
    gm_email = request.args.get("gmEmail", "all")

    logger.info(f"user_email: {user_email}")
    logger.info(f"gm_email: {gm_email}")

    if gm_email == "all":
        logger.info("Load my all GM message history")
        raw_messages, msg = CHAT_GROUP_MESSAGES_OP.fetch_my_chat_group_messages(
            user_email=user_email
        )
    else:
        logger.info("Load specific GM message history")
        raw_messages, msg = CHAT_GROUP_MESSAGES_OP.fetch_my_specific_chat_group_messages(
            chat_group_email=gm_email
        )

    message_history_dict = {}
    last_message_dict = {}
    ts_last_message_dict = {}
    if raw_messages:
        for raw_message in raw_messages:

            chat_group_email = str(raw_message[0])
            chat_group_name = str(raw_message[1])
            message_id = str(raw_message[2])
            content = str(raw_message[3])
            sender_email = str(raw_message[4])
            sender_name = str(raw_message[5])
            num_of_replies = str(raw_message[6])
            ts_sent = str(raw_message[7])

            new_message = {
                "messageIdWithChatEmail": f"{chat_group_email}-{message_id}",
                "messageId": message_id,
                "chatEmail": chat_group_email,
                "content": content,
                "sender": {
                    "userName": sender_name,
                    "userEmail": sender_email,
                    "avatar_img_path": f"/path/to/user/{chat_group_email}.jpg",
                },
                "numReplies": num_of_replies,
                "tsSent": ts_sent,
            }

            if chat_group_email in ts_last_message_dict:
                prev_ts_last_message = ts_last_message_dict[chat_group_email]
                if ts_sent > prev_ts_last_message:
                    last_message_dict[chat_group_email] = new_message
                    ts_last_message_dict[chat_group_email] = ts_sent
            else:
                last_message_dict[chat_group_email] = new_message
                ts_last_message_dict[chat_group_email] = ts_sent

            if chat_group_email in message_history_dict:
                message_history_dict[chat_group_email]["messages"].append(new_message)
                message_history_dict[chat_group_email]["latestMessage"] = last_message_dict[
                    chat_group_email
                ]
                message_history_dict[chat_group_email]["TSLastMessage"] = ts_last_message_dict[
                    chat_group_email
                ]
            else:
                message_history_dict[chat_group_email] = {
                    "chatEmail": chat_group_email,
                    "chatName": chat_group_name,
                    "messages": [new_message],
                    "latestMessage": last_message_dict[chat_group_email],
                    "TSLastMessage": ts_last_message_dict[chat_group_email],
                }

    message_history = list(message_history_dict.values())

    logger.info("============================================================")

    return jsonify({"message": "message history", "messageHistory": message_history}), 200


@app.route("/api/v1/chatGroup/myGroups/", methods=["GET"])
def api_myChatGroups():
    logger.info("Extracting all chat groups")
    user_email = request.args.get("userEmail")

    my_groups, msg = CHAT_GROUP_MEMBER_OP.fetch_my_attending_chat_groups(user_email)
    return jsonify(my_groups), 200


@app.route("/api/v1/chatGroup/create/", methods=["POST"])
def api_createChatGroup():
    logger.info("================ Create New Chat Group ================")

    data = request.get_json()
    user_email = data.get("userEmail")
    chat_group_name = data.get("chatName")
    chat_group_email = f"{chat_group_name}@weikiy.tech"

    logger.info(f"user_email: {user_email}")
    logger.info(f"chat_group_email: {chat_group_email}")

    try:
        res, msg = CHAT_GROUP_OP.create_new_chat_group(
            chat_group_email=chat_group_email,
            chat_group_name=chat_group_name,
            owner_email=user_email,
            created_at=get_jst_now_millisec_str(),
        )

        logger.info("Register the newly created user to chat group")
        res, msg = CHAT_GROUP_MEMBER_OP.add_user_to_chat_group(
            chat_group_email=chat_group_email,
            user_email=user_email,
            created_at=get_jst_now_millisec_str(),
        )
        logger.info(msg)

        session["joiningCGEmail"] = chat_group_email

        return (
            jsonify(
                {
                    "message": msg,
                    "chatName": chat_group_name,
                    "chatEmail": chat_group_email,
                }
            ),
            200,
        )

    except Exception as e:
        logger.error(traceback.format_exc())
        return jsonify({"message": "Failed to create new chat gropu"}), 401


def acknowledge(response):
    # This function will run when the client sends an acknowledgment
    print("Acknowledgment from client:", response)


@socketio.on("message")
def message(data):
    logger.info("================ Receive Message ================")

    sender_user_name = request.args.get("userName")
    sender_user_email = request.args.get("userEmail")
    message_body = data["message"]
    dest_cg_name = data["destCGName"]
    dest_cg_email = data["destCGEmail"]
    is_dm = data["isDm"]

    access_token = request.headers.get("Authorization")
    if access_token == "":
        emit(
            "auth_error",
            {"message": "Authorization token is missing or invalid"},
            to=dest_cg_email,
        )
    else:
        logger.info("Received message from client via socket")
        logger.info(f"Message: {message_body}")
        logger.info(f"Sender name: {sender_user_name}")
        logger.info(f"Sender email: {sender_user_email}")
        logger.info(f"Receiver name: {dest_cg_name}")
        logger.info(f"Receiver email: {dest_cg_email}")
        logger.info(f"is_dm: {is_dm}")
        logger.info(f"{sender_user_name} said: {message_body} (sent to {dest_cg_email})")

        sent_at = get_jst_now_millisec_str()

        if is_dm:
            message_id, msg = DIRECT_MESSAGE_MESSAGES_OP.insert_dm_message(
                sender_email=sender_user_email,
                receiver_email=dest_cg_email,
                message_body=message_body,
                sent_at=sent_at,
            )

            # API V2 request
            # 1. Get DM ID (This should be abolished)
            # Instead, get dm_id directory from frontend.
            method = "GET"
            url = f"{BASEURL}/dm/getDMId/"
            queries = {
                "user_1_email": sender_user_email,
                "user_2_email": dest_cg_email,
            }
            q = []
            for k, v in queries.items():
                q.append(f"{k}={v}")

            if q != []:
                url += "?{}".format("&".join(q))
            data = {}
            response = http_request_with_token(method, url, data, access_token)
            print(response)
            dm_id = response["dm_id"]

            if dm_id == None:
                # create new dm
                method = "POST"
                url = f"{BASEURL}/dm/create/"
                data = {
                    "user_1_email": sender_user_email,
                    "user_2_email": dest_cg_email,
                }
                response = http_request_with_token(method, url, data, access_token)
                dm_id = response["dm_id"]

            # 2. insert the message
            method = "POST"
            url = f"{BASEURL}/dm/addMessage/"
            data = {
                "dm_id": dm_id,
                "sender_email": sender_user_email,
                "receiver_email": dest_cg_email,
                "message_body": message_body,
            }
            response = http_request_with_token(method, url, data, access_token)

            message_id = int(response["message_id"])
            chat_id = int(dm_id)

        else:
            message_id, msg = CHAT_GROUP_MESSAGES_OP.insert_chat_group_message(
                chat_group_email=dest_cg_email,
                sender_email=sender_user_email,
                message_body=message_body,
                sent_at=sent_at,
            )

            # API V2 request
            # 1. Get GM ID (This should be abolished)
            # Instead, get gm_id directory from frontend.
            method = "GET"
            url = f"{BASEURL}/gm/getGMId/"
            queries = {
                "group_email": dest_cg_email,
            }
            q = []
            for k, v in queries.items():
                q.append(f"{k}={v}")

            if q != []:
                url += "?{}".format("&".join(q))
            data = {}
            response = http_request_with_token(method, url, data, access_token)
            gm_id = response["gm_id"]

            # 2. insert the message
            method = "POST"
            url = f"{BASEURL}/gm/addMessage/"
            data = {
                "gm_id": gm_id,
                "sender_email": sender_user_email,
                "message_body": message_body,
            }
            response = http_request_with_token(method, url, data, access_token)

            message_id = int(response["message_id"])
            chat_id = int(gm_id)

        if message_id not in [None, -1]:

            content = {
                "chatId": chat_id,
                "messageId": int(message_id),
                "chatName": dest_cg_name,
                "chatEmail": dest_cg_email,
                "isDm": is_dm,
                "isThread": False,
                "content": message_body,
                "sender": {
                    "userName": sender_user_name,
                    "userEmail": sender_user_email,
                    "avatarImgPath": "/path/to/user/image.jpg",
                },
                "tsSent": extract_ts_without_msec(sent_at),
            }

            logger.info("Broadcasting the following message to everyone")
            send(content, to=dest_cg_email, callback=acknowledge)
            logger.info(content)

        else:
            logger.warning("No message broadcasted")

    logger.info("=================================================")


@socketio.on("thread_message")
def thread_message(data):
    logger.info("================ Receive Thread Message ================")

    connected_user_email = request.args.get("userEmail")
    connected_user_name = request.args.get("userName")

    is_init = bool(data["isInit"])
    root_message_ts_sent = data["rootMessageTSSent"]
    thread_id = data["threadId"]
    is_dm = bool(data["isDm"])
    thread_message_body = data["threadMessage"]
    sender_user_email = data["senderEmail"]
    sender_user_name = data["senderName"]
    dest_cg_name = data["destCGName"]
    dest_cg_email = data["destCGEmail"]

    access_token = request.headers.get("Authorization")
    if access_token == "":
        emit(
            "auth_error",
            {"message": "Authorization token is missing or invalid"},
            to=dest_cg_email,
        )
    else:
        logger.info("Received message from client via socket")
        logger.info(f"Thread Id: {thread_id}")
        logger.info(f"Thread message: {thread_message_body}")
        logger.info(f"Sender name: {sender_user_name}")
        logger.info(f"Sender email: {sender_user_email}")
        logger.info(f"Receiver name: {dest_cg_name}")
        logger.info(f"Receiver email: {dest_cg_email}")
        logger.info(f"is_dm: {is_dm}")
        logger.info(f"Is Init message: {is_init}")
        logger.info(f"{sender_user_name} said: {thread_message_body} (sent to {dest_cg_email})")

        # Even "isInit" is true, if there is messages
        # in the thread already, do nothing in to latter steps.
        do_nothing = False

        if is_init:
            sent_at = root_message_ts_sent
            if is_dm:
                res, msg = DIRECT_MESSAGE_THREAD_MESSAGES_OP.check_if_dm_thread_existence(
                    sender_email=sender_user_email,
                    receiver_email=dest_cg_email,
                    thread_id=thread_id,
                )

                # API V2 request
                method = "GET"
                url = f"{BASEURL}/dm/getDMId/"
                queries = {
                    "user_1_email": sender_user_email,
                    "user_2_email": dest_cg_email,
                }
                q = []
                for k, v in queries.items():
                    q.append(f"{k}={v}")

                if q != []:
                    url += "?{}".format("&".join(q))
                data = {}
                response = http_request_with_token(method, url, data, access_token)
                dm_id = response["dm_id"]

                if dm_id == None:
                    raise "dm not found"
                else:
                    method = "GET"
                    url = f"{BASEURL}/dm/checkThreadExistence/"
                    queries = {
                        "dm_id": dm_id,
                        "thread_id": thread_id,
                    }
                    q = []
                    for k, v in queries.items():
                        q.append(f"{k}={v}")

                    if q != []:
                        url += "?{}".format("&".join(q))
                    data = {}
                    response = http_request_with_token(method, url, data, access_token)
                    res = response["dm_thread_exists"]
                    print("DM thread message inserted:", response)
            else:
                res, msg = CHAT_GROUP_THREAD_MESSAGES_OP.check_if_gm_thread_existence(
                    chat_group_email=dest_cg_email, thread_id=thread_id
                )

                # API V2 request
                method = "GET"
                url = f"{BASEURL}/gm/getGMId/"
                queries = {
                    "group_email": dest_cg_email,
                }
                q = []
                for k, v in queries.items():
                    q.append(f"{k}={v}")

                if q != []:
                    url += "?{}".format("&".join(q))
                data = {}
                response = http_request_with_token(method, url, data, access_token)
                gm_id = response["gm_id"]

                if gm_id == None:
                    raise "gm not found"
                else:
                    method = "GET"
                    url = f"{BASEURL}/gm/checkThreadExistence/"
                    queries = {
                        "gm_id": gm_id,
                        "thread_id": thread_id,
                    }
                    q = []
                    for k, v in queries.items():
                        q.append(f"{k}={v}")

                    if q != []:
                        url += "?{}".format("&".join(q))
                    data = {}
                    response = http_request_with_token(method, url, data, access_token)
                    res = response["gm_thread_exists"]
                    print("GM thread message inserted:", response)

            if res:
                do_nothing = True

        else:
            sent_at = get_jst_now_millisec_str()

        if is_dm:
            chat_group_email = (
                dest_cg_email if connected_user_email == sender_user_email else sender_user_email
            )
            chat_group_name = (
                dest_cg_name if connected_user_name == sender_user_name else sender_user_name
            )
        else:
            chat_group_email = dest_cg_email
            chat_group_name = dest_cg_name

        if do_nothing:
            logger.debug("Do Nothing")
            content = {
                "threadId": str(thread_id),
                "messageId": "-1",
                "chatName": chat_group_name,
                "chatEmail": chat_group_email,
                "isDm": is_dm,
                "isThread": True,
                "content": thread_message_body,
                "sender": {
                    "userName": sender_user_name,
                    "userEmail": sender_user_email,
                    "avatar_img_path": "/path/to/user/image.jpg",
                },
                "tsSent": extract_ts_without_msec(sent_at),
            }

        else:
            if is_dm:
                message_id, msg = DIRECT_MESSAGE_THREAD_MESSAGES_OP.insert_dm_thread_message(
                    thread_id=thread_id,
                    sender_email=sender_user_email,
                    receiver_email=dest_cg_email,
                    message_body=thread_message_body,
                    sent_at=sent_at,
                )

                # API V2 request
                # 1. Get DM ID (This should be abolished)
                # Instead, get dm_id directory from frontend.
                method = "GET"
                url = f"{BASEURL}/dm/getDMId/"
                queries = {
                    "user_1_email": sender_user_email,
                    "user_2_email": dest_cg_email,
                }
                q = []
                for k, v in queries.items():
                    q.append(f"{k}={v}")

                if q != []:
                    url += "?{}".format("&".join(q))
                data = {}
                response = http_request_with_token(method, url, data, access_token)
                dm_id = response["dm_id"]

                if dm_id == None:
                    raise "DM not found"

                # 2. insert the message
                method = "POST"
                url = f"{BASEURL}/dm/addThreadMessage/"
                data = {
                    "dm_id": dm_id,
                    "thread_id": thread_id,
                    "parent_message_id": thread_id,
                    "sender_email": sender_user_email,
                    "receiver_email": dest_cg_email,
                    "message_body": thread_message_body,
                }
                print("data:", data)
                response = http_request_with_token(method, url, data, access_token)

                message_id = int(response["thread_message_id"])
                chat_id = int(dm_id)

            else:
                message_id, msg = CHAT_GROUP_THREAD_MESSAGES_OP.insert_chat_group_thread_message(
                    chat_group_email=dest_cg_email,
                    thread_id=thread_id,
                    sender_email=sender_user_email,
                    message_body=thread_message_body,
                    sent_at=sent_at,
                )

                # API V2 request
                # 1. Get GM ID (This should be abolished)
                # Instead, get gm_id directory from frontend.
                method = "GET"
                url = f"{BASEURL}/gm/getGMId/"
                queries = {
                    "group_email": dest_cg_email,
                }
                q = []
                for k, v in queries.items():
                    q.append(f"{k}={v}")

                if q != []:
                    url += "?{}".format("&".join(q))
                data = {}
                response = http_request_with_token(method, url, data, access_token)
                gm_id = response["gm_id"]

                if gm_id == None:
                    raise "GM not found"

                # 2. insert the message
                method = "POST"
                url = f"{BASEURL}/gm/addThreadMessage/"
                data = {
                    "gm_id": gm_id,
                    "thread_id": thread_id,
                    "parent_message_id": thread_id,
                    "sender_email": sender_user_email,
                    "receiver_email": dest_cg_email,
                    "message_body": thread_message_body,
                }
                print("data:", data)
                response = http_request_with_token(method, url, data, access_token)

                message_id = int(response["thread_message_id"])
                chat_id = int(gm_id)

            content = {
                "chatId": chat_id,
                "threadId": int(thread_id),
                "messageId": message_id,
                "chatName": chat_group_name,
                "chatEmail": chat_group_email,
                "isDm": is_dm,
                "isThread": True,
                "content": thread_message_body,
                "sender": {
                    "userName": sender_user_name,
                    "userEmail": sender_user_email,
                    "avatarImgPath": "/path/to/user/image.jpg",
                },
                "tsSent": extract_ts_without_msec(sent_at),
            }

        logger.info("Broadcasting the following thread message to everyone")

        send(content, to=dest_cg_email, callback=acknowledge)

        logger.info(content)

    logger.info("=================================================")


@socketio.on("join")
def handle_join(data):
    logger.info("============== Joining DM/GM ==============")

    joining_cg_email = data["joiningCGEmail"]
    joining_cg_name = data["joiningCGName"]
    is_dm = bool(data["isDm"])
    user_email = data["userEmail"]
    user_name, msg = USER_INFO_OP.get_user_name_from_email(user_email)

    access_token = request.headers.get("Authorization")
    if access_token == "":
        emit(
            "auth_error",
            {"message": "Authorization token is missing or invalid"},
        )
    else:
        logger.info(f"Joining to (email): {joining_cg_email}")
        logger.info(f"Joining to (name): {joining_cg_name}")
        logger.info(f"Attendee email: {user_email}")
        logger.info(f"Attendee name: {user_name}")
        logger.info(f"is_dm: {is_dm}")

        join_room(joining_cg_email)
        logger.info(f"{user_email} has joined the group `{joining_cg_email}`")

        if is_dm:
            # Check if the DM exists. If not, create DM.
            dm_id, msg = DIRECT_MESSAGE_OP.get_dm_id(
                user_1_email=joining_cg_email, user_2_email=user_email
            )
            if dm_id == -1:
                new_dm_id, msg = DIRECT_MESSAGE_OP.create_new_dm(
                    user_1_email=joining_cg_email,
                    user_2_email=user_email,
                    created_at=get_jst_now_millisec_str(),
                )
        else:
            # Register if the user is not joined the group yet
            res, error_msg = CHAT_GROUP_MEMBER_OP.check_if_user_is_joining_chat_group(
                chat_group_email=joining_cg_email, user_email=user_email
            )
            if res not in [None, -1, -2]:
                res, msg = CHAT_GROUP_MEMBER_OP.add_user_to_chat_group(
                    chat_group_email=joining_cg_email,
                    user_email=user_email,
                    created_at=get_jst_now_millisec_str(),
                )
                logger.info(f"`{user_email}` has registered into `{joining_cg_email}`")

            # API V2 request
            # 1. Get DM ID (This should be abolished)
            # Instead, get dm_id directory from frontend.
            method = "GET"
            url = f"{BASEURL}/gm/getGMId/"
            queries = {
                "group_email": joining_cg_email,
            }
            q = []
            for k, v in queries.items():
                q.append(f"{k}={v}")

            if q != []:
                url += "?{}".format("&".join(q))
            data = {}
            response = http_request_with_token(method, url, data, access_token)
            print(response)
            gm_id = response["gm_id"]

            # 2. Join the GM
            method = "POST"
            url = f"{BASEURL}/gm/join/"
            data = {"gm_id": gm_id, "attendee_email": user_email}
            response = http_request_with_token(method, url, data, access_token)
            print(response)

    logger.info("=================================================")


@socketio.on("leave")
def handle_leave(data):
    logger.info("============== Leaving Chat Group ==============")

    leaving_cg_email = data["leavingCGEmail"]
    user_email = data["userEmail"]
    user_name, msg = USER_INFO_OP.get_user_name_from_email(user_email)

    logger.info(f"Leaving from (email): {leaving_cg_email}")
    logger.info(f"Leaving user email: {user_email}")
    logger.info(f"Leaving user name: {user_name}")

    leave_room(leaving_cg_email)

    logger.info(f"{user_email} has left the group `{leaving_cg_email}`")

    logger.info("=================================================")


@socketio.on("connect")
def connect():
    logger.info("============== New WS Connection ==============")

    user_name = request.args.get("userName")
    user_email = request.args.get("userEmail")

    access_token = request.headers.get("Authorization")
    if access_token == "":
        emit(
            "auth_error",
            {"message": "Authorization token is missing or invalid"},
        )
    else:
        logger.info(f"Connected user name: {user_name}")
        logger.info(f"Connected user email: {user_email}")

        if user_name not in ["", "null"]:
            session["joiningCGEmail"] = user_email

            # join to myself which is used for DM
            join_room(user_email)

            try:
                my_dms, msg = DIRECT_MESSAGE_OP.fetch_my_attending_dms(user_email)

                # API V2 request
                method = "GET"
                url = f"{BASEURL}/dm/getAllMyDMEmails/"
                queries = {
                    "user_email": user_email,
                }
                q = []
                for k, v in queries.items():
                    q.append(f"{k}={v}")

                if q != []:
                    url += "?{}".format("&".join(q))
                data = {}
                response = http_request_with_token(method, url, data, access_token)
                my_dms = response["dm_emails"]

                for dm in my_dms:
                    logger.debug(f"`{user_email}` joins to `{dm}`")
                    join_room(dm)

                my_chat_groups, msg = CHAT_GROUP_MEMBER_OP.fetch_my_attending_chat_groups(
                    user_email
                )

                # API V2 request
                method = "GET"
                url = f"{BASEURL}/gm/getAllMyGMEmails/"
                queries = {
                    "attendee_email": user_email,
                }
                q = []
                for k, v in queries.items():
                    q.append(f"{k}={v}")

                if q != []:
                    url += "?{}".format("&".join(q))
                data = {}
                response = http_request_with_token(method, url, data, access_token)
                my_chat_groups = response["gm_emails"]

                for cg in my_chat_groups:
                    logger.debug(f"`{user_email}` joins to `{cg}`")
                    join_room(cg)

            except Exception as e:
                logger.error(traceback.format_exc())

    logger.info("=================================================")


@socketio.on("disconnect")
def disconnect(auth):
    logger.info("============== WS Disconnected ==============")

    current_cg_email = request.args.get("current_cg_email")
    user_email = request.args.get("userEmail")
    user_name = request.args.get("userName")

    logger.info(f"Disconnected from (email): {current_cg_email}")
    logger.info(f"Disconnected user name: {user_name}")
    logger.info(f"Disconnected user email: {user_email}")

    logger.info("=================================================")


if __name__ == "__main__":
    socketio.run(app, debug=True, port=8889, host="0.0.0.0")
