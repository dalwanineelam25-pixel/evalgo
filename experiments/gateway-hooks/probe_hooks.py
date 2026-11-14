# Experiment: which LiteLLM hooks fire for /v1/messages, and what they see.
import json
from fastapi import HTTPException
from litellm.integrations.custom_logger import CustomLogger

LOG = "/data/hooks.jsonl"

def w(**k):
    with open(LOG, "a") as f:
        f.write(json.dumps(k, default=str) + "\n")

class Probe(CustomLogger):
    async def async_pre_call_hook(self, user_api_key_dict, cache, data, call_type):
        w(hook="pre_call", call_type=call_type, keys=sorted(data.keys()), model=data.get("model"))
        if "REJECT" in json.dumps(data.get("messages", "")):
            raise HTTPException(status_code=500, detail="evalgo fault: injected 500")
        return data

    async def async_post_call_success_hook(self, data, user_api_key_dict, response):
        w(hook="post_success", type=type(response).__name__, preview=str(response)[:300])
        return response

    async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
        w(hook="log_success", call_type=kwargs.get("call_type"), model=kwargs.get("model"),
          cost=kwargs.get("response_cost"), keys=sorted(kwargs.keys())[:60],
          resp_type=type(response_obj).__name__, usage=str(getattr(response_obj, "usage", None) or (response_obj.get("usage") if isinstance(response_obj, dict) else None)))

    async def async_log_failure_event(self, kwargs, response_obj, start_time, end_time):
        w(hook="log_failure", exc=str(kwargs.get("exception"))[:300])

probe = Probe()
