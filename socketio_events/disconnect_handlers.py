import sys

sys.path.append("..")

from flask import request


from utils.custom_logger import CustomLogger

logger = CustomLogger.setup_logger()


def register_disconnect_events(socketio):
    @socketio.on("disconnect")
    def handle_disconnect(auth):
        logger.info("============== WS Disconnected ==============")
        logger.debug("request.args:", request.args)
        logger.info("=================================================")
