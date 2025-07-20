import traceback
from datetime import timedelta
from flask import Flask, request, session
from flask_socketio import join_room, leave_room, send, SocketIO, emit
from flask_cors import CORS
from flask_jwt_extended import JWTManager
from utils.common import (
    get_jst_now_millisec_str,
    extract_ts_without_msec,
    get_jst_now_without_millisec_str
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


@app.before_request
def make_session_permanent():
    # REF: https://msiz07-flask-docs-ja.readthedocs.io/ja/latest/config.html#PERMANENT_SESSION_LIFETIME
    session.permanent = True


def acknowledge(response):
    # This function will run when the client sends an acknowledgment
    print("Acknowledgment from client:", response)


@socketio.on("connect")
def connect():
    logger.info("============== New WS Connection ==============")

    team_id = request.args.get("teamId")
    connected_user_id = request.args.get("userId")
    connected_user_name = request.args.get("userName")
    access_token = request.headers.get("Authorization")

    if access_token == "":
        emit(
            "auth_error",
            {"message": "Authorization token is missing or invalid"},
        )
    else:
        logger.info(f"Connected team_id: {team_id}")
        logger.info(f"Connected user name: {connected_user_name}")
        logger.info(f"Connected user Id: {connected_user_id}")

        if connected_user_name not in ["", "null", None]:
            try:
                # API V2 request
                method = "GET"
                url = f"{BASEURL}/dm/getAllMyDMIds/"
                queries = {"user_id": connected_user_id}
                q = []
                for k, v in queries.items():
                    q.append(f"{k}={v}")

                if q != []:
                    url += "?{}".format("&".join(q))
                data = {}
                print(url)
                response = http_request_with_token(method, url, data, access_token)
                print(response)
                my_dms = response["dm_ids"]

                for dm in my_dms:
                    logger.debug(f"`{connected_user_name}` joins to `dm-{dm}`")
                    join_room(f"dm-{dm}")

                # API V2 request
                method = "GET"
                url = f"{BASEURL}/gm/getAllMyGMIds/"
                queries = {"attendee_id": connected_user_id}
                q = []
                for k, v in queries.items():
                    q.append(f"{k}={v}")

                if q != []:
                    url += "?{}".format("&".join(q))
                data = {}
                print(url)
                response = http_request_with_token(method, url, data, access_token)
                print(response)
                my_chat_groups = response["gm_ids"]

                for cg in my_chat_groups:
                    logger.debug(f"`{connected_user_name}` joins to `gm-{cg}`")
                    join_room(f"gm-{cg}")

                # API V2 request
                method = "GET"
                url = f"{BASEURL}/project/getTeamProjects/"
                queries = {"attendee_id": connected_user_id, "team_id": team_id}
                q = []
                for k, v in queries.items():
                    q.append(f"{k}={v}")

                if q != []:
                    url += "?{}".format("&".join(q))
                data = {}
                print(url)
                response = http_request_with_token(method, url, data, access_token)
                print(response)

                for project in response:
                    if "projectId" in project:
                        project_id = project["projectId"]
                        logger.debug(f"`{connected_user_name}` joins to project `prj-{project_id}`")
                        join_room(f"prj-{project_id}")
                    else:
                        logger.error("projectId not found for api/v2/project/getTeamProjects/")
                        emit(
                            "param_error",
                            {"message": "projectId not found for api/v2/project/getTeamProjects/"},
                        )

            except Exception as e:
                logger.error(traceback.format_exc())

    logger.info("=================================================")


@socketio.on("disconnect")
def disconnect(auth):
    logger.info("============== WS Disconnected ==============")

    connected_user_id = request.args.get("userId")
    connected_user_name = request.args.get("userName")

    logger.info(f"Disconnected user name: {connected_user_name}")
    logger.info(f"Disconnected user Id: {connected_user_id}")

    logger.info("=================================================")


@socketio.on("join")
def handle_join(data):
    logger.info("============== Joining DM/GM ==============")

    connected_users_team_id = request.args.get("teamId")
    connected_user_id = request.args.get("userId")
    connected_user_name = request.args.get("userName")

    joining_chat_id = data["joiningCGId"]
    joining_chat_name = data["joiningCGName"]
    dm_partner_user_id = data["dmPartnerUserId"]  # use only if id_dm == True
    is_dm = bool(data["isDm"])
    chat_type = int(data["chatType"])

    access_token = request.headers.get("Authorization")
    if access_token == "":
        emit(
            "auth_error",
            {"message": "Authorization token is missing or invalid"},
        )
        logger.error("Authorization token is missing or invalid")
    else:
        logger.info(f"Team Id: {connected_users_team_id}")
        logger.info(f"Joining to (Id): {joining_chat_id}")
        logger.info(f"Joining to (name): {joining_chat_name}")
        logger.info(f"Attendee Id: {connected_user_id}")
        logger.info(f"is_dm: {is_dm}")

        # Join DM
        if is_dm:
            # if dm doesn't exist, create it.
            if int(joining_chat_id) == -1:
                if dm_partner_user_id == "" or dm_partner_user_id == None:
                    emit(
                        "param_error",
                        {"message": "dmPartnerUserId is wrong"},
                    )
                    logger.error("Authorization token is missing or invalid")
                else:
                    # Check DM existence
                    method = "GET"
                    url = f"{BASEURL}/dm/checkExistence/"
                    queries = {
                        "team_id": connected_users_team_id,
                        "user_1_id": connected_user_id,
                        "user_2_id": dm_partner_user_id,
                    }
                    q = []
                    for k, v in queries.items():
                        q.append(f"{k}={v}")
                    if q != []:
                        url += "?{}".format("&".join(q))
                    data = {}
                    print(url)
                    response = http_request_with_token(method, url, data, access_token)
                    print(response)

                    if response.get("dm_exists", None) == None:
                        print("[ERROR]:",response)
                    else:
                        # Create DM
                        method = "POST"
                        url = f"{BASEURL}/dm/create/"
                        data = {"team": connected_users_team_id, "user_1_id": connected_user_id, "user_2_id": dm_partner_user_id}
                        print("url:", url)
                        response = http_request_with_token(method, url, data, access_token)
                        print(response)
                        joining_chat_id = response["dm_id"]
                        
                        message_body = [
                                { "type": "paragraph", "content": [{ "type": "text", "text": "Joined", "styles": {} }] },
                                { "type": "paragraph", "content": [{ "type": "text", "text": "", "styles": {} }] }
                                ]
                        
                        # Get user info
                        method = "GET"
                        url = f"{BASEURL}/team/getTeamMemberInfo/"
                        queries = {"team_id": connected_users_team_id,"user_id": connected_user_id}
                        q = []
                        for k, v in queries.items():
                            q.append(f"{k}={v}")

                        if q != []:
                            url += "?{}".format("&".join(q))
                        data = {}
                        print(url)
                        sender = http_request_with_token(method, url, data, access_token)
                        
                        method = "GET"
                        url = f"{BASEURL}/team/getTeamMemberInfo/"
                        queries = {"team_id": connected_users_team_id,"user_id": dm_partner_user_id}
                        q = []
                        for k, v in queries.items():
                            q.append(f"{k}={v}")

                        if q != []:
                            url += "?{}".format("&".join(q))
                        data = {}
                        print(url)
                        receiver = http_request_with_token(method, url, data, access_token)
                        
                        # Add initial message
                        method = "POST"
                        url = f"{BASEURL}/dm/addMessage/"
                        data = {
                            "dm_id": joining_chat_id,
                            "sender_id": connected_user_id,
                            "receiver_id": dm_partner_user_id,
                            "message_body": message_body,
                        }
                        print("url:", url)
                        response = http_request_with_token(method, url, data, access_token)
                        print(response)
                        
                        try:
                            # TODO: Need to consider the case that the first line 
                            # (i.e., message_body[0]) is empty but later exists.
                            content_text = message_body[0]["content"][-1][
                                "text"
                            ]
                        except:
                            print("In join WS",message_body)
                            content_text = "Failed to get text..."
                                
                        content = {
                            "wsType": "chat",
                            "chatId": joining_chat_id,
                            "messageId": 1,
                            "chatName": joining_chat_name,
                            "isDm": is_dm,
                            "chatType": chat_type,
                            "dmPartnerUser": receiver,
                            "isThread": False,
                            "content": message_body,
                            "contentText": content_text,
                            "sender": sender,
                            "taskId": None,
                            "taskStatus": None,
                            "tsSent": get_jst_now_without_millisec_str(),
                        }
                        
                        join_room(f"dm-{joining_chat_id}")
                        send_to = f"dm-{joining_chat_id}"
                        logger.info(f"Broadcasting the following message to everyone in `{send_to}`")
                        send(content, to=send_to, callback=acknowledge)
                        
                    logger.info(f"{connected_user_name} has joined the group `dm-{joining_chat_id}`")
                    join_room(f"dm-{joining_chat_id}")
        else:
            # Join GM
            if chat_type == 2:
                # API V2 request
                method = "POST"
                url = f"{BASEURL}/gm/join/"
                data = {"gm_id": joining_chat_id, "attendee_id": connected_user_id}
                print("url:", url)
                response = http_request_with_token(method, url, data, access_token)
                print(response)
                
                logger.info(f"{connected_user_name} has joined the group `gm-{joining_chat_id}`")
                join_room(f"gm-{joining_chat_id}")
            # Join PM(Project)
            elif chat_type == 3:
                # API V2 request
                method = "POST"
                url = f"{BASEURL}/project/join/"
                data = {"team_id": connected_users_team_id,"project_id":joining_chat_id, "attendee_id": connected_user_id}
                print("url:", url)
                response = http_request_with_token(method, url, data, access_token)
                print(response)
                
                logger.info(f"{connected_user_name} has joined the group `gm-{joining_chat_id}`")
                join_room(f"gm-{joining_chat_id}")
            else:
                print("Unexpected chatType:",chat_type)


    logger.info("=================================================")


@socketio.on("join_project")
def join_project(data):
    logger.info("============== Joining Project ==============")


@socketio.on("leave")
def handle_leave(data):
    logger.info("============== Leaving Chat Group ==============")

    leaving_cg_id = data["leavingCGId"]
    user_id = data["userId"]

    logger.info(f"Leaving from (Id): {leaving_cg_id}")
    logger.info(f"Leaving user Id: {user_id}")

    leave_room(leaving_cg_id)

    logger.info(f"{user_id} has left the group `{leaving_cg_id}`")

    logger.info("=================================================")


@socketio.on("message")
def message(data):
    logger.info("================ Receive Message ================")

    team_id = request.args.get("teamId")
    sender_user_name = request.args.get("userName")
    sender_user_id = request.args.get("userId")
    access_token = request.headers.get("Authorization")

    message_body = data["message"]
    dest_cg_name = data["destCGName"]
    dest_cg_id = int(data["destCGId"])
    is_dm = data["isDm"]
    chat_type = int(data["chatType"])
    dm_partner_user_id = data["dmPartnerUserId"]
    task_id = data["taskId"]
    task_status = data["taskStatus"]
    system_user_id = data["systemUserId"]

    logger.info("Received message from client via socket")
    logger.info(f"Message: {message_body}")
    logger.info(f"Sender name: {sender_user_name}")
    logger.info(f"Sender Id: {sender_user_id}")
    logger.info(f"Receiver name: {dest_cg_name}")
    logger.info(f"Receiver Id: {dest_cg_id}")
    logger.info(f"dm_partner_user_id: {dm_partner_user_id}")
    logger.info(f"is_dm: {is_dm}")
    logger.info(f"{sender_user_name} said: {message_body} (sent to {dest_cg_id})")

    if access_token in ["", None]:
        logger.error(f"Something wrong in access_token: {access_token}")
        emit(
            "auth_error",
            {"message": "Authorization token is missing or invalid"},
            to=dest_cg_id,
        )
    elif is_dm == True and (dm_partner_user_id == None or dm_partner_user_id == ""):
        logger.error(f"dm_partner_user_id is required to send dm message: {dm_partner_user_id}")
        emit(
            "params_error",
            {"message": "dm_partner_user_id is required to send dm message"},
            to=dest_cg_id,
        )
    else:
        sent_at = get_jst_now_millisec_str()
        message_id = None
        if is_dm:
            if dest_cg_id == -1:
                # Check DM existence
                method = "GET"
                url = f"{BASEURL}/dm/checkExistence/"
                queries = {
                    "team_id": team_id,
                    "user_1_id": sender_user_id,
                    "user_2_id": dm_partner_user_id,
                }
                q = []
                for k, v in queries.items():
                    q.append(f"{k}={v}")
                if q != []:
                    url += "?{}".format("&".join(q))
                data = {}
                print(url)
                response = http_request_with_token(method, url, data, access_token)
                print(response)

                if response.get("dm_exists", None) == None:
                    print("[ERROR]:",response)
                    dest_cg_id=None
                else:
                    # Create DM
                    method = "POST"
                    url = f"{BASEURL}/dm/create/"
                    data = {"team": team_id, "user_1_id": sender_user_id, "user_2_id": dm_partner_user_id}
                    print("url:", url)
                    response = http_request_with_token(method, url, data, access_token)
                    print(response)
                    dest_cg_id = int(response["dm_id"])

            if dest_cg_id:
                # insert the dm message
                method = "POST"
                url = f"{BASEURL}/dm/addMessage/"
                data = {
                    "dm_id": dest_cg_id,
                    "sender_id": sender_user_id,
                    "receiver_id": dm_partner_user_id,
                    "message_body": message_body,
                }
                print("url:", url)
                response = http_request_with_token(method, url, data, access_token)
                print(response)
                message_id = int(response["message_id"])
                chat_id = dest_cg_id

        else:
            if dest_cg_id == -1:
                logger.error("GM Id is wrong.")
            elif chat_type == 2:
                # insert the gm message
                method = "POST"
                url = f"{BASEURL}/gm/addMessage/"
                data = {
                    "gm_id": dest_cg_id,
                    "sender_id": sender_user_id,
                    "message_body": message_body,
                }
                print("url:", url)
                response = http_request_with_token(method, url, data, access_token)
                print(response)
                message_id = int(response["message_id"])
                chat_id = dest_cg_id
            elif chat_type == 3:
                # If `system_user_id` is passed from frontend, the message is coming from system.
                # Not from actual users.
                if system_user_id:
                    sender_user_id = system_user_id
                    
                if task_id == None:
                    print("[ERROR] task_id not found")
                    
                # insert the gm message
                method = "POST"
                url = f"{BASEURL}/pm/singleMessage/"
                data = {
                    "project_id": dest_cg_id,
                    "sender_id": sender_user_id,
                    "message_body": message_body,
                    "task_id": task_id,
                }
                print("url:", url)
                response = http_request_with_token(method, url, data, access_token)
                print(response)
                message_id = int(response["message_id"])
                chat_id = dest_cg_id

        if message_id not in [None, -1]:
            try:
                # TODO: Need to consider the case that the first line 
                # (i.e., message_body[0]) is empty but later exists.
                content_text = message_body[0]["content"][-1][
                    "text"
                ]
            except:
                print("In message WS",message_body)
                content_text = "Failed to get text..."
                
            # Get user info
            method = "GET"
            url = f"{BASEURL}/team/getTeamMemberInfo/"
            queries = {"team_id": team_id,"user_id": sender_user_id}
            q = []
            for k, v in queries.items():
                q.append(f"{k}={v}")

            if q != []:
                url += "?{}".format("&".join(q))
            data = {}
            print(url)
            sender = http_request_with_token(method, url, data, access_token)
            
            if is_dm:
                method = "GET"
                url = f"{BASEURL}/team/getTeamMemberInfo/"
                queries = {"team_id": team_id,"user_id": dm_partner_user_id}
                q = []
                for k, v in queries.items():
                    q.append(f"{k}={v}")

                if q != []:
                    url += "?{}".format("&".join(q))
                data = {}
                print(url)
                receiver = http_request_with_token(method, url, data, access_token)
            else:
                receiver = None
            
                    
            content = {
                "wsType": "chat",
                "chatId": chat_id,
                "systemUserId": system_user_id,
                "messageId": int(message_id),
                "chatName": dest_cg_name,
                "isDm": is_dm,
                "chatType": chat_type,
                "dmPartnerUser": receiver,
                "isThread": False,
                "content": message_body,
                "contentText": content_text,
                "sender": sender,
                "taskId": int(task_id) if task_id else None,
                "taskStatus": int(task_status) if task_status else None,
                "tsSent": extract_ts_without_msec(sent_at),
            }

            if chat_type in [1,2]:
                send_to = f"dm-{dest_cg_id}" if is_dm else f"gm-{dest_cg_id}"
            else:
                send_to = f"prj-{dest_cg_id}"
            logger.info(f"Broadcasting the following message to everyone in `{send_to}`")
            send(content, to=send_to, callback=acknowledge)
            logger.info(content)

        else:
            logger.warning("No message broadcasted")

    logger.info("=================================================")


@socketio.on("thread_message")
def thread_message(data):
    logger.info("================ Receive Thread Message ================")

    team_id = request.args.get("teamId")
    connected_user_name = request.args.get("userName")
    access_token = request.headers.get("Authorization")

    is_init = bool(data["isInit"])
    root_message_ts_sent = data["rootMessageTSSent"]
    root_message_sender_id = data["rootMessageSenderId"] if data["rootMessageSenderId"] else None
    root_message_receiver_id = data["rootMessageReceiverId"] if data["rootMessageReceiverId"] else None
    thread_id = int(data["threadId"]) if data["threadId"] else None
    is_dm = bool(data["isDm"])
    chat_type = int(data["chatType"])
    dm_partner_user_id = data["dmPartnerUserId"]
    thread_message_body = data["threadMessage"]
    sender_user_id = data["senderId"]
    sender_user_name = data["senderName"]
    dest_cg_name = data["destCGName"]
    dest_cg_id = int(data["destCGId"])
    task_id = data["taskId"]
    system_user_id = data["systemUserId"]

    logger.info("Received message from client via socket")
    logger.info(f"Thread Id: {thread_id}")
    logger.info(f"Thread message: {thread_message_body}")
    logger.info(f"Sender name: {sender_user_name}")
    logger.info(f"Sender Id: {sender_user_id}")
    logger.info(f"Receiver name: {dest_cg_name}")
    logger.info(f"Receiver Id: {dm_partner_user_id}")
    logger.info(f"is_dm: {is_dm}")
    logger.info(f"root_message_ts_sent: {root_message_ts_sent}")
    logger.info(f"root_message_sender_id: {root_message_sender_id}")
    logger.info(f"root_message_receiver_id: {root_message_receiver_id}")
    logger.info(f"Is Init message: {is_init}")
    logger.info(f"{sender_user_name} said: {thread_message_body} (sent to {dm_partner_user_id})")

    if access_token in ["", None]:
        logger.error(f"Something wrong in access_token: {access_token}")
        emit(
            "auth_error",
            {"message": "Authorization token is missing or invalid"},
            to=dest_cg_id,
        )
    elif is_dm == True and (dm_partner_user_id == None or dm_partner_user_id == ""):
        logger.error(f"dm_partner_user_id is required to send dm message: {dm_partner_user_id}")
        emit(
            "params_error",
            {"message": "dm_partner_user_id is required to send dm message"},
            to=dest_cg_id,
        )
    elif dest_cg_id == -1:
        """
        DM must exist cause this is thread message handler.
        Thead can't exist without DM.
        """
        logger.error("Unexpected dest_cg_id: -1")
        emit(
            "params_error",
            {"message": "Unexpected dest_cg_id: -1"},
            to=dest_cg_id,
        )
    else:
        # Even "isInit" is true, if there is messages
        # in the thread already, do nothing in to latter steps.
        do_nothing = False

        if is_init:
            sent_at = root_message_ts_sent
            sender_user_id = root_message_sender_id
            receiver_user_id = root_message_receiver_id
            if is_dm:
                # API V2 request
                method = "GET"
                url = f"{BASEURL}/dm/checkThreadExistence/"
                queries = {
                    "dm_id": dest_cg_id,
                    "thread_id": thread_id,
                }
                q = []
                for k, v in queries.items():
                    q.append(f"{k}={v}")
                if q != []:
                    url += "?{}".format("&".join(q))
                data = {}
                print(url)
                response = http_request_with_token(method, url, data, access_token)
                res = response["dm_thread_exists"]
            else:
                # API V2 request
                method = "GET"
                url = f"{BASEURL}/gm/checkThreadExistence/"
                queries = {
                    "gm_id": dest_cg_id,
                    "thread_id": thread_id,
                }
                q = []
                for k, v in queries.items():
                    q.append(f"{k}={v}")

                if q != []:
                    url += "?{}".format("&".join(q))
                data = {}
                print(url)
                response = http_request_with_token(method, url, data, access_token)
                res = response["gm_thread_exists"]

            # If a thead exists already, do nothing.
            if res:
                do_nothing = True

        else:
            sent_at = get_jst_now_millisec_str()
            receiver_user_id = dm_partner_user_id

        if is_dm:
            chat_group_name = (
                dest_cg_name if connected_user_name == sender_user_name else sender_user_name
            )
        else:
            chat_group_name = dest_cg_name

        if do_nothing:
            logger.debug("Do Nothing")
            content = {"chatId": None}
        else:
            if chat_type == 1:
                # API V2 request
                # insert the message
                method = "POST"
                url = f"{BASEURL}/dm/addThreadMessage/"
                data = {
                    "dm_id": dest_cg_id,
                    "thread_id": thread_id,
                    "parent_message_id": thread_id,
                    "sender_id": sender_user_id,
                    "receiver_id": receiver_user_id,
                    "message_body": thread_message_body,
                    "task": int(task_id) if task_id else None,
                }
                if is_init:
                    data["ts_sent"] = root_message_ts_sent
                    
                print("url:", url)
                response = http_request_with_token(method, url, data, access_token)
                print("DM thread added")
                print(response)
                message_id = int(response["thread_message_id"])
            elif chat_type == 2:
                # API V2 request
                # insert the message
                method = "POST"
                url = f"{BASEURL}/gm/addThreadMessage/"
                data = {
                    "gm_id": dest_cg_id,
                    "thread_id": thread_id,
                    "parent_message_id": thread_id,
                    "sender_id": sender_user_id,
                    "message_body": thread_message_body,
                    "task": int(task_id) if task_id else None,
                }
                if is_init:
                    data["ts_sent"] = root_message_ts_sent
                    
                print("url:", url)
                response = http_request_with_token(method, url, data, access_token)
                print(response)
                message_id = int(response["thread_message_id"])
            elif chat_type == 3:
                if system_user_id:
                    sender_user_id = system_user_id
                # insert the pm thread message
                method = "POST"
                url = f"{BASEURL}/pm/singleThreadMessage/"
                data = {
                    "project_id": dest_cg_id,
                    "thread_id": thread_id,
                    "parent_message_id": thread_id,
                    "sender_id": sender_user_id,
                    "message_body": thread_message_body,
                    "task": int(task_id) if task_id else None,
                }
                if is_init:
                    data["ts_sent"] = root_message_ts_sent
                    
                print("url:", url)
                response = http_request_with_token(method, url, data, access_token)
                print(response)
                message_id = int(response["thread_message_id"])

            if message_id not in [None, -1]:
                try:
                    # TODO: Need to consider the case that the first line 
                    # (i.e., message_body[0]) is empty but later exists.
                    content_text = thread_message_body[0]["content"][-1][
                        "text"
                    ]
                except:
                    print("In thread message WS:",thread_message_body)
                    content_text = "Failed to get text..."
                
                # Get user info
                method = "GET"
                url = f"{BASEURL}/team/getTeamMemberInfo/"
                queries = {"team_id": team_id,"user_id": sender_user_id}
                q = []
                for k, v in queries.items():
                    q.append(f"{k}={v}")

                if q != []:
                    url += "?{}".format("&".join(q))
                data = {}
                print(url)
                sender = http_request_with_token(method, url, data, access_token)
                
                if is_dm:
                    method = "GET"
                    url = f"{BASEURL}/team/getTeamMemberInfo/"
                    queries = {"team_id": team_id,"user_id": dm_partner_user_id}
                    q = []
                    for k, v in queries.items():
                        q.append(f"{k}={v}")

                    if q != []:
                        url += "?{}".format("&".join(q))
                    data = {}
                    print(url)
                    receiver = http_request_with_token(method, url, data, access_token)
                else:
                    receiver = None

                
                content = {
                    "wsType": "chat",
                    "chatId": dest_cg_id,
                    "systemUserId": system_user_id,
                    "threadId": int(thread_id),
                    "messageId": message_id,
                    "chatName": chat_group_name,
                    "isDm": is_dm,
                    "chatType": chat_type,
                    "dmPartnerUser": receiver,
                    "isThread": True,
                    "content": thread_message_body,
                    "contentText": content_text,
                    "sender":sender,
                    "taskId": int(task_id) if task_id else None,
                    "taskStatus": None,
                    "tsSent": extract_ts_without_msec(sent_at),
                }
            else:
                content = {"chatId": None}

        logger.info("Broadcasting the following thread message to everyone")

        if chat_type in [1,2]:
            send_to = f"dm-{dest_cg_id}" if is_dm else f"gm-{dest_cg_id}"
        else:
            send_to = f"prj-{dest_cg_id}"
        logger.info(f"Broadcasting the following message to everyone in `{send_to}`")
        send(content, to=send_to, callback=acknowledge)
        logger.info(content)

    logger.info("=================================================")


@socketio.on("task_comment")
def task_comment(data):
    logger.info("================ Receive Task Comment ================")

    connected_user_id = request.args.get("userId")
    access_token = request.headers.get("Authorization")

    # API V2 request
    method = "POST"
    url = f"{BASEURL}/task/addComment/"
    post_body = {
        "task_id": data["task_id"],
        "sender_id": connected_user_id,
        "comment_body": data["comment_body"],
    }
    print("url:", url)
    response = http_request_with_token(method, url, post_body, access_token)
    print(response)

    response_data = {
        "wsType": "task",
        "projectId": data["project_id"],
        "taskId": response["task"],
        "commentId": response["comment_id"],
        "commentBody": response["comment_body"],
        "tsSent": response["ts_sent_at"],
        "senderId": response["sender"],
    }

    send_to = f"prj-{data["project_id"]}"
    logger.debug(f"`{connected_user_id}` sent to `{send_to}`")
    send(response_data, to=send_to, callback=acknowledge)


if __name__ == "__main__":
    socketio.run(app, debug=True, port=8889, host="0.0.0.0")
