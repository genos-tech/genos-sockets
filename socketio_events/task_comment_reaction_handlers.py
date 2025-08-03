import sys

sys.path.append("..")

from flask_socketio import send
from flask import  request
from pprint import pprint

from utils.callback_ack import acknowledge
from utils.custom_logger import CustomLogger
from django_request_handlers.main_handler import methodType, http_request_with_token


logger = CustomLogger.setup_logger()


def register_task_comment_reaction_events(socketio):
    @socketio.on("task_comment_reaction")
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
                url="task/comment/reaction/", 
                data={
                "team_id": data["team_id"],
                "sender_id": connected_user_id,
                "task_id": data["task_id"],
                "comment_id": data["comment_id"],
                "reaction_emoji": data["reaction_emoji"],
            })
        
        elif method_type == methodType.DELETE.value:
            response = http_request_with_token(
                access_token=access_token, 
                method=methodType.DELETE, 
                url="task/comment/reaction/", 
                queries={
                "team_id": data["team_id"],
                "sender_id": connected_user_id,
                "task_id": data["task_id"],
                "comment_id": data["comment_id"],
                "reaction_emoji": data["reaction_emoji"]
            })
        
        send_to = f"prj-{data["project_id"]}"
        logger.debug(f"`{connected_user_id}` sent to `{send_to}`")
        send({"result":"Task comment reacted","wsType":"task"}, to=send_to, callback=acknowledge)