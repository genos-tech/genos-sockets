import sys

sys.path.append("..")

from flask_socketio import send
from flask import  request
from pprint import pprint

from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger
from django_request_handlers.main_handler import methodType, http_request_with_token


logger = CustomLogger.setup_logger()


def register_message_reaction_events(socketio):
    @socketio.on("message_reaction")
    def handle_reaction(data):
        logger.info("================ Receive Task Comment ================")
        logger.debug("request.args:")
        pprint(request.args)
        logger.debug("data:")
        pprint(data)
        
        connected_user_id = request.args.get("userId")
        access_token = request.headers.get("Authorization")
        
        method_type = data["method_type"]

        if method_type == methodType.POST.value:
            response = http_request_with_token(
                access_token=access_token, 
                method=methodType.POST, 
                url="chat/reaction/", 
                data={
                "team_id": data["team_id"],
                "sender_id": connected_user_id,
                "chat_type": data["chat_type"],
                "chat_id": data["chat_id"],
                "message_id": data["message_id"],
                "is_thread_binary": data["is_thread_binary"],
                "reaction_emoji": data["reaction_emoji"],
            })
        
        elif method_type == methodType.DELETE.value:
            response = http_request_with_token(
                access_token=access_token, 
                method=methodType.DELETE, 
                url="chat/reaction/", 
                queries={
                "team_id": data["team_id"],
                "sender_id": connected_user_id,
                "chat_type": data["chat_type"],
                "chat_id": data["chat_id"],
                "message_id": data["message_id"],
                "is_thread_binary": data["is_thread_binary"],
                "reaction_emoji": data["reaction_emoji"]
            })

        updated_message={}
        if int(data["is_thread_binary"]) == 0:
            if int(data["chat_type"]) == 1:
                updated_message = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="dm/message/",
                    queries={
                        "user_id": connected_user_id,
                        "dm_id": data["chat_id"],
                        "message_id": data["message_id"]
                    },
                )
                updated_message["isDm"] = True
            elif int(data["chat_type"]) == 2:
                updated_message = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="gm/message/",
                    queries={
                        "user_id": connected_user_id,
                        "gm_id": data["chat_id"],
                        "message_id": data["message_id"]
                    },
                )
                updated_message["isDm"] = False
            elif int(data["chat_type"]) in [3, 4]:
                updated_message = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="pm/message/",
                    queries={
                        "user_id": connected_user_id,
                        "project_id": data["chat_id"],
                        "message_id": data["message_id"]
                    },
                )
                updated_message["isDm"] = False
            
            updated_message["isThread"] = False
        else:
            if int(data["chat_type"]) == 1:
                updated_message = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="dm/threadMessage/",
                    queries={
                        "user_id": connected_user_id,
                        "dm_id": data["chat_id"],
                        "thread_id": data["thread_id"],
                        "message_id": data["message_id"]
                    },
                )
                updated_message["isDm"] = True
            elif int(data["chat_type"]) == 2:
                updated_message = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="gm/threadMessage/",
                    queries={
                        "user_id": connected_user_id,
                        "gm_id": data["chat_id"],
                        "thread_id": data["thread_id"],
                        "message_id": data["message_id"]
                    },
                )
                updated_message["isDm"] = False
            elif int(data["chat_type"]) in [3, 4]:
                updated_message = http_request_with_token(
                    access_token=access_token,
                    method=methodType.GET,
                    url="pm/threadMessage/",
                    queries={
                        "user_id": connected_user_id,
                        "project_id": data["chat_id"],
                        "thread_id": data["thread_id"],
                        "message_id": data["message_id"]
                    },
                )
                updated_message["isDm"] = False
                
            updated_message["isThread"] = True
            
        dm_partner_user_id = http_request_with_token(
            access_token=access_token,
            method=methodType.GET,
            url="team/getTeamMemberInfo/",
            queries={"team_id": data["team_id"], "user_id": data["dm_partner_user_id"]},
        )

        updated_message["wsType"] = "chat"
        updated_message["isReactionUpdated"] = True
        updated_message["chatType"] = data["chat_type"]
        updated_message["chatName"] = data["chat_name"]
        updated_message["dmPartnerUser"] = dm_partner_user_id
        updated_message["sender"] = updated_message["sender"]
        updated_message["isEdited"] = True
        

        send_to = None
        match int(data["chat_type"]):
            case 1:
                send_to = f"dm-{data["chat_id"]}"
            case 2:
                send_to = f"gm-{data["chat_id"]}"
            case 3:
                send_to = f"prj-{data["chat_id"]}"
            case 4:
                send_to = f"prj-{data["chat_id"]}"

        if send_to:
            logger.info(f"Broadcasting the following message to everyone in `{send_to}`")
            send(updated_message, to=send_to, callback=acknowledge)
            pprint(updated_message)
        else:
            logger.info(
                f"Failed to set `send_to` variable due to unexpected `chat_type`: {data["chat_type"]}"
            )
