import json

from lib.action import NetboxBaseAction
from st2client.client import Client
from st2client.models import KeyValuePair


class NetboxHTTPAction(NetboxBaseAction):
    """
    Action to call netbox api and return response.
    """

    def run(self, endpoint_uri, http_verb, get_detail_route_eligible, fail_non_2xx=None, **kwargs):
        """
        StackStorm action entry point.
        """
        # Determine effective fail_non_2xx behavior:
        # - If the caller explicitly provided fail_non_2xx (True/False), honor that.
        # - Otherwise, fall back to the pack-level default_fail_non_2xx config
        #   option (default False).
        if fail_non_2xx is None:
            effective_fail_non_2xx = self.config.get("default_fail_non_2xx", False)
        else:
            effective_fail_non_2xx = fail_non_2xx
        if http_verb == "get":
            id_param = kwargs.get("id")
            if get_detail_route_eligible and id_param:
                # Scalar or 1-elem list -> detail route; multi-elem list -> list filter
                if isinstance(id_param, (list, tuple)):
                    if len(id_param) == 1:
                        detail_id = id_param[0]
                        kwargs.pop("id")
                        endpoint_uri = "{}{}/".format(endpoint_uri, str(detail_id))
                        self.logger.debug(
                            "endpoint_uri transformed to {} (single id from list)".format(
                                endpoint_uri
                            )
                        )
                    # else: len > 1 -> keep id in kwargs for list filter, no endpoint change
                else:
                    # scalar id -> detail route
                    detail_id = kwargs.pop("id")
                    endpoint_uri = "{}{}/".format(endpoint_uri, str(detail_id))
                    self.logger.debug(
                        "endpoint_uri transformed to {} because id was passed".format(
                            endpoint_uri
                        )
                    )

            if kwargs.get("save_in_key_store") and not kwargs.get(
                "save_in_key_store_key_name"
            ):
                return (
                    False,
                    "save_in_key_store_key_name MUST be used with save_in_key_store!",
                )

            result = self.make_request(endpoint_uri, http_verb, **kwargs)

            if effective_fail_non_2xx:
                # Return error rather than storing it in the keystone.
                if result["status"] not in range(200, 300):
                    return (False, result)

            if kwargs["save_in_key_store"]:
                # save the result in the st2 keystore
                client = Client(base_url="http://localhost")
                key_name = kwargs["save_in_key_store_key_name"]
                client.keys.update(
                    KeyValuePair(
                        name=key_name,
                        value=json.dumps(result),
                        ttl=kwargs["save_in_key_store_ttl"],
                    )
                )

                return (True, "Result stored in st2 key {}".format(key_name))

        else:
            result = self.make_request(endpoint_uri, http_verb, **kwargs)

        # To maintain backward compatibility, this action always returns True (success) event
        # when the netbox http return status is not OK.  action_succeeded is set to True and
        # will only be set to False if the `fail_non_2xx` argument is set to True _and_ netbox
        # http return code is not 2xx.
        action_succeeded = True

        if effective_fail_non_2xx:
            action_succeeded = result.get("status") in range(200, 300)

        return (action_succeeded, result)
