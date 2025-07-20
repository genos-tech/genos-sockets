import sys

sys.path.append("..")

import traceback
from flask_socketio import emit
from flask_socketio import join_room, emit
from flask import request

from utils.custom_logger import CustomLogger
from utils.djnago_backend_api import BASEURL, http_request_with_token

logger = CustomLogger.setup_logger()


def register_connect_events(socketio):
    @socketio.on("connect")
    def handle_connect():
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
                            logger.debug(
                                f"`{connected_user_name}` joins to project `prj-{project_id}`"
                            )
                            join_room(f"prj-{project_id}")
                        else:
                            logger.error("projectId not found for api/v2/project/getTeamProjects/")
                            emit(
                                "param_error",
                                {
                                    "message": "projectId not found for api/v2/project/getTeamProjects/"
                                },
                            )

                except Exception as e:
                    logger.error(traceback.format_exc())

        logger.info("=================================================")
