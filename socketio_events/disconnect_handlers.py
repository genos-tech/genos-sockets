import sys

sys.path.append("..")

from flask import request


from utils.custom_logger import CustomLogger

logger = CustomLogger.setup_logger()


def register_disconnect_events(socketio):
    @socketio.on("disconnect")
    def handle_disconnect(auth):
        logger.info("============== WS Disconnected ==============")

        connected_user_id = request.args.get("userId")
        connected_user_name = request.args.get("userName")

        logger.info(f"Disconnected user name: {connected_user_name}")
        logger.info(f"Disconnected user Id: {connected_user_id}")

        logger.info("=================================================")
