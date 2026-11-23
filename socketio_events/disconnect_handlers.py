import sys

sys.path.append("..")

from flask import request

from utils import flood_limits
from utils.custom_logger import CustomLogger

logger = CustomLogger.setup_logger()


def register_disconnect_events(socketio):
    @socketio.on("disconnect")
    def handle_disconnect():
        logger.info(f"disconnect: user={request.args.get('userId')}")
        flood_limits.release(request.sid, "/")
