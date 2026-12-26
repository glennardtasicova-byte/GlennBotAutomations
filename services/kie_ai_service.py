import json
import os
import time
from typing import Any, Dict, List, Optional

from core.config import HTTP_SESSION

KIE_AI_API_BASE = "https://api.kie.ai/api/v1"
KIE_KITTEN_WORKFLOW_CANONICAL_SLOT = "glennbot_kie_kitten_autopost"
KIE_KITTEN_WORKFLOW_FILENAME = "KittenCouple_KieAI_MultiPlatform_AutoPost_Workflow.json"
KIE_KITTEN_TRIGGER_EVENT = "trigger.kie_kitten_video"

DEFAULT_KIE_KITTEN_COUPLE_PROMPT = (
    "Create a random, funny, adorable, and highly entertaining short video featuring two tiny, fluffy kittens who act like a young boyfriend and girlfriend.\n\n"
    "**CHARACTERS:**\n\n"
    "1. **Orange Kitten (Boyfriend):** A tiny, adorable, fluffy orange kitten with small ears, round innocent eyes, and a cute baby face. He has a young, playful, slightly dramatic personality. His voice should sound like a very young boy speaking English.\n\n"
    "2. **White Kitten (Girlfriend):** A tiny, adorable, fluffy white kitten with small ears, round innocent eyes, and a cute baby face. She has a playful, slightly bossy, sassy, and easily annoyed personality. Her voice should sound like a very young girl speaking English.\n\n"
    "**STORY AND SCENARIO:**\n\n"
    "Every generated video must feature a completely RANDOM and DIFFERENT situation involving the two kittens. They behave like a real young couple who constantly argue over the smallest, silliest, and most ridiculous things.\n\n"
    "Their arguments should be funny, innocent, spontaneous, and relatable to couples. They might argue about food, sharing toys, attention, jealousy, sleeping positions, personal space, or other unexpected everyday situations.\n\n"
    "**DIALOGUE AND VOICES:**\n\n"
    "- Both kittens must speak natural English.\n"
    "- Their voices must sound extremely young, cute, soft, and adorable, like little children.\n"
    "- Give each kitten a distinct voice and personality.\n"
    "- Include funny conversations, playful disagreements, dramatic reactions, and unexpected comebacks.\n"
    "- Make their dialogue sound natural and spontaneous rather than scripted or robotic.\n"
    "- Synchronize their mouth movements with their dialogue as naturally as possible.\n\n"
    "**VIDEO STYLE:**\n\n"
    "- Ultra-realistic, photorealistic kittens.\n"
    "- Extremely cute facial expressions and body language.\n"
    "- Cinematic lighting and high-quality visuals.\n"
    "- Natural kitten movements and realistic fur details.\n"
    "- Funny comedic timing and entertaining interactions.\n"
    "- Both kittens must remain visually consistent throughout the video.\n\n"
    "**RANDOMIZATION RULE:**\n\n"
    "IMPORTANT: Every time this prompt is used, invent a completely NEW scenario, new argument, new dialogue, and a different funny ending. Avoid repeating previous situations or conversations. Be creative and unpredictable.\n\n"
    "The result should feel like a new episode of an adorable kitten boyfriend-and-girlfriend comedy series.\n\n"
    "Make the video funny, heartwarming, cute, and entertaining enough that viewers would want to watch more episodes."
)

KIE_VEO_MODEL_OPTIONS = [
    {
        "id": "veo3_lite",
        "label": "Veo 3.1 Lite (Recommended · 30 cr / 8s @ 720p · Native Audio)",
        "outer_model": "veo-3-1",
        "extend_tier": "lite",
        "credits_720p": 30,
        "credits_1080p": 35,
        "supports_extend": True,
        "default": True,
    },
]

KIE_VEO_DURATION_OPTIONS = [
    {"seconds": 8, "segments": 1, "extend_steps": 0, "label": "8s (1×8s · ~30 cr @ 720p)"},
    {"seconds": 16, "segments": 2, "extend_steps": 1, "label": "16s (8s + Extend · ~60 cr @ 720p · Best for 80 Free Credits)", "default": True},
    {"seconds": 24, "segments": 3, "extend_steps": 2, "label": "24s (8s + 2×Extend · ~90 cr @ 720p)"},
]


def get_kie_ai_api_key() -> str:
    return str(os.getenv("KIE_AI_API_KEY") or "").strip()


def _kie_headers() -> Dict[str, str]:
    api_key = get_kie_ai_api_key()
    if not api_key:
        raise RuntimeError(
            "KIE_AI_API_KEY is not configured in .env yet. Add KIE_AI_API_KEY=<your_key> to .env and restart GlennBot."
        )
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def normalize_kie_veo_model(model: Any) -> str:
    """Normalizes Veo 3.1 tier names to Kie.ai's active 'veo3_lite' tier."""
    raw = str(model or "veo3_lite").strip().lower()
    if raw in ("veo3_lite", "veo-3.1-lite", "veo-3-1-lite", "veo3.1-lite", "lite", "veo-3-1"):
        return "veo3_lite"
    # Kie.ai deprecated veo3_fast and veo3 quality tiers as of 2026-12-09; map safely to veo3_lite.
    if raw in ("veo3_fast", "veo3", "fast", "quality"):
        return "veo3_lite"
    return "veo3_lite"


def normalize_kie_resolution(resolution: Any) -> str:
    raw = str(resolution or "720p").strip().lower()
    if raw in ("1080p", "1080"):
        return "1080p"
    return "720p"


def normalize_kie_aspect_ratio(aspect_ratio: Any) -> str:
    raw = str(aspect_ratio or "9:16").strip()
    if raw in ("9:16", "16:9", "Auto"):
        return raw
    if raw.lower() == "auto":
        return "Auto"
    return "9:16"


def estimate_kie_veo_plan(
    model: Any = "veo3_lite",
    resolution: Any = "720p",
    target_duration_seconds: Any = 16,
    aspect_ratio: Any = "9:16",
) -> Dict[str, Any]:
    """Pure planner for Kie.ai Veo 3.1 Lite segment count, extend steps, and estimated credit cost."""
    clean_model = normalize_kie_veo_model(model)
    clean_res = normalize_kie_resolution(resolution)
    clean_ar = normalize_kie_aspect_ratio(aspect_ratio)
    try:
        raw_dur = int(float(target_duration_seconds or 16))
    except Exception:
        raw_dur = 16
    if raw_dur <= 10:
        segments = 1
    elif raw_dur <= 18:
        segments = 2
    else:
        segments = 3
    total_seconds = segments * 8
    extend_steps = segments - 1
    base_credits = 35 if clean_res == "1080p" else 30
    extend_credits_each = 30
    estimated_credits = base_credits + (extend_steps * extend_credits_each)
    mode_label = (
        f"1×8s ({clean_res})"
        if extend_steps == 0
        else f"8s + {extend_steps}×Extend = {total_seconds}s ({clean_res})"
    )
    return {
        "model": clean_model,
        "outer_model": "veo-3-1",
        "extend_tier": "lite",
        "resolution": clean_res,
        "aspect_ratio": clean_ar,
        "segments": segments,
        "extend_steps": extend_steps,
        "target_duration_seconds": total_seconds,
        "estimated_credits": estimated_credits,
        "summary": f"{clean_ar} · {mode_label} · ~{estimated_credits} cr",
    }


def build_kie_veo_generate_payload(
    prompt: str,
    model: str = "veo3_lite",
    resolution: str = "720p",
    aspect_ratio: str = "9:16",
    generation_type: str = "TEXT_2_VIDEO",
    enable_translation: bool = False,
    seeds: Optional[int] = None,
    watermark: str = "",
) -> Dict[str, Any]:
    """Builds the exact Kie.ai POST /api/v1/jobs/createTask payload for Veo 3.1 Lite."""
    clean_prompt = str(prompt or "").strip()
    if not clean_prompt:
        raise ValueError("Missing 'prompt' for Kie.ai Veo 3.1 Lite video generation.")
    clean_model = normalize_kie_veo_model(model)
    clean_res = normalize_kie_resolution(resolution)
    clean_ar = normalize_kie_aspect_ratio(aspect_ratio)
    clean_gen_type = str(generation_type or "TEXT_2_VIDEO").strip().upper()
    if clean_gen_type not in ("TEXT_2_VIDEO", "FIRST_AND_LAST_FRAMES_2_VIDEO", "REFERENCE_2_VIDEO"):
        clean_gen_type = "TEXT_2_VIDEO"

    input_obj: Dict[str, Any] = {
        "prompt": clean_prompt,
        "model": clean_model,
        "generation_type": clean_gen_type,
        "aspect_ratio": clean_ar,
        "resolution": clean_res,
        "enable_translation": bool(enable_translation),
    }
    if seeds is not None:
        try:
            seed_int = int(seeds)
            if 10000 <= seed_int <= 99999:
                input_obj["seeds"] = seed_int
        except Exception:
            pass
    wm = str(watermark or "").strip()
    if wm:
        input_obj["watermark"] = wm

    return {
        "model": "veo-3-1",
        "input": input_obj,
    }


def build_kie_veo_extend_payload(
    task_id: str,
    prompt: str,
    extend_tier: str = "lite",
    seeds: Optional[int] = None,
    watermark: str = "",
) -> Dict[str, Any]:
    """Builds the exact Kie.ai POST /api/v1/jobs/createTask payload for Veo 3.1 Video Extension."""
    clean_task_id = str(task_id or "").strip()
    if not clean_task_id:
        raise ValueError("Missing 'task_id' for Kie.ai Veo 3.1 video extension.")
    clean_prompt = str(prompt or "").strip()
    if not clean_prompt:
        raise ValueError("Missing 'prompt' for Kie.ai Veo 3.1 video extension.")
    clean_tier = str(extend_tier or "lite").strip().lower()
    if clean_tier not in ("lite",):
        clean_tier = "lite"

    input_obj: Dict[str, Any] = {
        "task_id": clean_task_id,
        "prompt": clean_prompt,
        "model": clean_tier,
    }
    if seeds is not None:
        try:
            seed_int = int(seeds)
            if 10000 <= seed_int <= 99999:
                input_obj["seeds"] = seed_int
        except Exception:
            pass
    wm = str(watermark or "").strip()
    if wm:
        input_obj["watermark"] = wm

    return {
        "model": "veo/extend",
        "input": input_obj,
    }


def _extract_url_list(obj: Any) -> List[str]:
    if isinstance(obj, str):
        u = obj.strip()
        return [u] if u.startswith(("http://", "https://")) else []
    if isinstance(obj, list):
        out: List[str] = []
        for item in obj:
            if isinstance(item, str) and item.strip().startswith(("http://", "https://")):
                out.append(item.strip())
            elif isinstance(item, dict):
                for k in ("url", "videoUrl", "video_url", "downloadUrl", "download_url"):
                    v = str(item.get(k) or "").strip()
                    if v.startswith(("http://", "https://")):
                        out.append(v)
                        break
        return out
    return []


def parse_kie_record_info(raw_response: Any, task_id: str = "") -> Dict[str, Any]:
    """Pure parser for Kie.ai GET /api/v1/jobs/recordInfo (and veo/record-info) payloads."""
    if not isinstance(raw_response, dict):
        return {
            "status": "error",
            "task_id": task_id,
            "message": "Invalid non-JSON response from Kie.ai.",
        }

    code = raw_response.get("code")
    if code is not None and int(code) != 200:
        msg = str(raw_response.get("msg") or raw_response.get("message") or f"Kie.ai API error code {code}").strip()
        return {
            "status": "error",
            "task_id": task_id,
            "kie_code": int(code),
            "message": msg,
            "raw": raw_response,
        }

    data = raw_response.get("data") if isinstance(raw_response.get("data"), dict) else raw_response
    resolved_task_id = str(data.get("taskId") or data.get("task_id") or task_id or "").strip()

    state_raw = str(data.get("state") or "").strip().lower()
    success_flag = data.get("successFlag")
    if not state_raw and success_flag is not None:
        sf_map = {0: "generating", 1: "success", 2: "fail", 3: "fail"}
        try:
            state_raw = sf_map.get(int(success_flag), "generating")
        except Exception:
            state_raw = "generating"
    if not state_raw:
        state_raw = "generating"

    is_complete = state_raw in ("success", "completed", "complete")
    is_failed = state_raw in ("fail", "failed", "error", "canceled", "cancelled")

    # Parse resultJson (stringified JSON in /api/v1/jobs/recordInfo) or direct info dict
    parsed_result: Dict[str, Any] = {}
    raw_result_json = data.get("resultJson") or data.get("result_json")
    if isinstance(raw_result_json, dict):
        parsed_result = raw_result_json
    elif isinstance(raw_result_json, str) and raw_result_json.strip():
        try:
            loaded = json.loads(raw_result_json)
            if isinstance(loaded, dict):
                parsed_result = loaded
        except Exception:
            parsed_result = {}

    info_obj = data.get("info") if isinstance(data.get("info"), dict) else {}
    nested_data = parsed_result.get("data") if isinstance(parsed_result.get("data"), dict) else {}
    nested_info = parsed_result.get("info") if isinstance(parsed_result.get("info"), dict) else {}

    def _collect_first(keys: List[str]) -> List[str]:
        for src in (parsed_result, nested_data, nested_info, info_obj, data):
            if not isinstance(src, dict):
                continue
            for k in keys:
                if k in src:
                    urls = _extract_url_list(src.get(k))
                    if urls:
                        return urls
        return []

    full_result_urls = _collect_first(["fullResultUrls", "full_result_urls"])
    result_urls = _collect_first(["resultUrls", "result_urls", "videoUrls", "video_urls", "videoUrl", "video_url"])
    origin_urls = _collect_first(["originUrls", "origin_urls"])

    primary_video_url = ""
    if full_result_urls:
        primary_video_url = full_result_urls[0]
    elif result_urls:
        primary_video_url = result_urls[0]
    elif origin_urls:
        primary_video_url = origin_urls[0]

    fail_msg = str(
        data.get("failMsg")
        or data.get("fail_msg")
        or data.get("errorMessage")
        or data.get("error_message")
        or ""
    ).strip()

    return {
        "status": "success",
        "task_id": resolved_task_id,
        "render_status": state_raw,
        "complete": bool(is_complete and primary_video_url),
        "state_success": bool(is_complete),
        "failed": bool(is_failed),
        "video_url": primary_video_url,
        "download_url": primary_video_url,
        "has_full_stitched": bool(full_result_urls),
        "full_result_urls": full_result_urls,
        "result_urls": result_urls,
        "origin_urls": origin_urls,
        "error_message": fail_msg,
        "credits_consumed": data.get("creditsConsumed") or data.get("consumeCredits"),
        "raw": raw_response,
    }


def _extract_kie_http_error(resp: Any) -> str:
    try:
        payload = resp.json()
        if isinstance(payload, dict):
            msg = payload.get("msg") or payload.get("message") or payload.get("error") or payload.get("detail")
            if msg:
                return str(msg)[:320]
    except Exception:
        pass
    return (getattr(resp, "text", "") or f"HTTP {getattr(resp, 'status_code', 502)}")[:320]


def kie_get_account_sync() -> Dict[str, Any]:
    """Queries GET https://api.kie.ai/api/v1/chat/credit for live Kie.ai credit balance."""
    api_key = get_kie_ai_api_key()
    if not api_key:
        return {
            "status": "unconfigured",
            "configured": False,
            "credits": None,
            "message": "KIE_AI_API_KEY is not set in .env yet.",
        }
    try:
        resp = HTTP_SESSION.get(
            f"{KIE_AI_API_BASE}/chat/credit",
            headers=_kie_headers(),
            timeout=15,
        )
        if resp.status_code != 200:
            return {
                "status": "error",
                "configured": True,
                "credits": None,
                "http_status": resp.status_code,
                "message": _extract_kie_http_error(resp),
            }
        data = resp.json() if resp.content else {}
        code = int(data.get("code") or 0) if isinstance(data, dict) and data.get("code") is not None else 200
        if code != 200:
            return {
                "status": "error",
                "configured": True,
                "credits": None,
                "kie_code": code,
                "message": str(data.get("msg") or f"Kie.ai returned code {code}"),
            }
        credits_val = data.get("data") if isinstance(data, dict) else None
        return {
            "status": "success",
            "configured": True,
            "credits": credits_val,
            "raw": data,
        }
    except Exception as exc:
        return {
            "status": "error",
            "configured": True,
            "credits": None,
            "message": str(exc),
        }


def kie_create_veo_video_sync(body: Dict[str, Any]) -> Dict[str, Any]:
    """Starts a Veo 3.1 Lite video generation task on Kie.ai via POST /api/v1/jobs/createTask."""
    prompt_val = str(body.get("prompt") or DEFAULT_KIE_KITTEN_COUPLE_PROMPT).strip()
    model_val = normalize_kie_veo_model(body.get("model") or "veo3_lite")
    resolution_val = normalize_kie_resolution(body.get("resolution") or "720p")
    aspect_ratio = normalize_kie_aspect_ratio(body.get("aspect_ratio") or "9:16")
    generation_type = str(body.get("generation_type") or "TEXT_2_VIDEO").strip().upper()
    enable_translation = bool(body.get("enable_translation", False))
    seeds = body.get("seeds")
    watermark = str(body.get("watermark") or "").strip()

    try:
        headers = _kie_headers()
    except RuntimeError as cfg_err:
        return {"status": "error", "configured": False, "message": str(cfg_err)}

    try:
        payload = build_kie_veo_generate_payload(
            prompt=prompt_val,
            model=model_val,
            resolution=resolution_val,
            aspect_ratio=aspect_ratio,
            generation_type=generation_type,
            enable_translation=enable_translation,
            seeds=seeds,
            watermark=watermark,
        )
    except ValueError as ve:
        return {"status": "error", "message": str(ve)}

    try:
        resp = HTTP_SESSION.post(
            f"{KIE_AI_API_BASE}/jobs/createTask",
            headers=headers,
            json=payload,
            timeout=45,
        )
        if resp.status_code not in (200, 201, 202):
            return {
                "status": "error",
                "http_status": resp.status_code,
                "message": f"Kie.ai Veo generate failed ({resp.status_code}): {_extract_kie_http_error(resp)}",
                "request_payload": payload,
            }
        data = resp.json() if resp.content else {}
        code = int(data.get("code") or 0) if isinstance(data, dict) and data.get("code") is not None else 200
        if code != 200:
            return {
                "status": "error",
                "http_status": 402 if code == 402 else 400,
                "kie_code": code,
                "message": f"Kie.ai Veo generate rejected ({code}): {data.get('msg') or 'Unknown error'}",
                "raw": data,
            }
        task_data = data.get("data") if isinstance(data.get("data"), dict) else {}
        task_id = str(task_data.get("taskId") or task_data.get("task_id") or "").strip()
        if not task_id:
            return {
                "status": "error",
                "message": "Kie.ai createTask succeeded without returning a 'taskId'.",
                "raw": data,
            }
        return {
            "status": "success",
            "task_id": task_id,
            "taskId": task_id,
            "model": model_val,
            "resolution": resolution_val,
            "aspect_ratio": aspect_ratio,
            "raw": data,
        }
    except Exception as exc:
        return {"status": "error", "message": f"Kie.ai generate request exception: {exc}"}


def kie_extend_veo_video_sync(body: Dict[str, Any]) -> Dict[str, Any]:
    """Starts a Veo 3.1 Lite video extension task on Kie.ai via POST /api/v1/jobs/createTask (model='veo/extend')."""
    source_task_id = str(body.get("task_id") or body.get("taskId") or "").strip()
    prompt_val = str(body.get("prompt") or "").strip()
    extend_tier = str(body.get("extend_tier") or body.get("tier") or "lite").strip().lower()
    seeds = body.get("seeds")
    watermark = str(body.get("watermark") or "").strip()

    try:
        headers = _kie_headers()
    except RuntimeError as cfg_err:
        return {"status": "error", "configured": False, "message": str(cfg_err)}

    try:
        payload = build_kie_veo_extend_payload(
            task_id=source_task_id,
            prompt=prompt_val,
            extend_tier=extend_tier,
            seeds=seeds,
            watermark=watermark,
        )
    except ValueError as ve:
        return {"status": "error", "message": str(ve)}

    try:
        resp = HTTP_SESSION.post(
            f"{KIE_AI_API_BASE}/jobs/createTask",
            headers=headers,
            json=payload,
            timeout=45,
        )
        if resp.status_code not in (200, 201, 202):
            return {
                "status": "error",
                "http_status": resp.status_code,
                "message": f"Kie.ai Veo extend failed ({resp.status_code}): {_extract_kie_http_error(resp)}",
                "request_payload": payload,
            }
        data = resp.json() if resp.content else {}
        code = int(data.get("code") or 0) if isinstance(data, dict) and data.get("code") is not None else 200
        if code != 200:
            return {
                "status": "error",
                "http_status": 402 if code == 402 else 400,
                "kie_code": code,
                "message": f"Kie.ai Veo extend rejected ({code}): {data.get('msg') or 'Unknown error'}",
                "raw": data,
            }
        task_data = data.get("data") if isinstance(data.get("data"), dict) else {}
        new_task_id = str(task_data.get("taskId") or task_data.get("task_id") or "").strip()
        if not new_task_id:
            return {
                "status": "error",
                "message": "Kie.ai veo/extend succeeded without returning a 'taskId'.",
                "raw": data,
            }
        return {
            "status": "success",
            "task_id": new_task_id,
            "taskId": new_task_id,
            "source_task_id": source_task_id,
            "extend_tier": "lite",
            "raw": data,
        }
    except Exception as exc:
        return {"status": "error", "message": f"Kie.ai extend request exception: {exc}"}


def kie_get_task_status_sync(task_id: str) -> Dict[str, Any]:
    """Queries GET https://api.kie.ai/api/v1/jobs/recordInfo?taskId=<task_id>."""
    clean_id = str(task_id or "").strip()
    if not clean_id:
        return {"status": "error", "message": "Missing Kie.ai 'task_id'."}
    try:
        headers = _kie_headers()
    except RuntimeError as cfg_err:
        return {"status": "error", "configured": False, "message": str(cfg_err)}
    try:
        resp = HTTP_SESSION.get(
            f"{KIE_AI_API_BASE}/jobs/recordInfo",
            headers=headers,
            params={"taskId": clean_id},
            timeout=30,
        )
        if resp.status_code != 200:
            return {
                "status": "error",
                "task_id": clean_id,
                "http_status": resp.status_code,
                "message": f"Kie.ai recordInfo failed ({resp.status_code}): {_extract_kie_http_error(resp)}",
            }
        raw_data = resp.json() if resp.content else {}
        return parse_kie_record_info(raw_data, task_id=clean_id)
    except Exception as exc:
        return {"status": "error", "task_id": clean_id, "message": f"Kie.ai status check exception: {exc}"}


def kie_wait_for_task_sync(body: Dict[str, Any]) -> Dict[str, Any]:
    """Polls Kie.ai recordInfo until the Veo 3.1 Lite task succeeds, fails, or times out.
    Also accepts optional `previous_video_urls` (for extension tasks) so if Kie.ai returns only the
    continuation segment without `fullResultUrls`, the caller receives `clip_urls` + `needs_ffmpeg_stitch=True`."""
    task_id = str(body.get("task_id") or body.get("taskId") or "").strip()
    if not task_id:
        return {"status": "error", "message": "Missing 'task_id' for Kie.ai render wait."}
    try:
        poll_interval = max(2.0, min(float(body.get("poll_interval_seconds") or 6.0), 30.0))
    except Exception:
        poll_interval = 6.0
    try:
        max_wait = max(15.0, min(float(body.get("max_wait_seconds") or 480.0), 900.0))
    except Exception:
        max_wait = 480.0

    prev_urls_raw = body.get("previous_video_urls")
    prev_urls: List[str] = []
    if isinstance(prev_urls_raw, list) and prev_urls_raw:
        prev_urls = [str(u or "").strip() for u in prev_urls_raw if str(u or "").strip().startswith(("http://", "https://"))]
    elif isinstance(body.get("previous_video_url"), str):
        pu = str(body.get("previous_video_url") or "").strip()
        if pu.startswith(("http://", "https://")):
            prev_urls = [pu]

    started = time.time()
    polls = 0
    while True:
        polls += 1
        st = kie_get_task_status_sync(task_id)
        if st.get("status") != "success":
            return {**st, "polls": polls, "elapsed_seconds": round(time.time() - started, 2)}
        if st.get("complete") and st.get("video_url"):
            video_url = str(st.get("video_url") or "")
            has_full = bool(st.get("has_full_stitched"))
            clip_urls = list(prev_urls)
            if video_url and (not clip_urls or clip_urls[-1] != video_url):
                clip_urls.append(video_url)
            needs_ffmpeg_stitch = bool(prev_urls) and (not has_full) and (len(clip_urls) >= 2)
            return {
                "status": "success",
                "task_id": task_id,
                "render_status": "success",
                "complete": True,
                "video_url": video_url,
                "download_url": video_url,
                "has_full_stitched": has_full,
                "full_result_urls": st.get("full_result_urls") or [],
                "result_urls": st.get("result_urls") or [video_url],
                "clip_urls": clip_urls,
                "needs_ffmpeg_stitch": needs_ffmpeg_stitch,
                "credits_consumed": st.get("credits_consumed"),
                "polls": polls,
                "elapsed_seconds": round(time.time() - started, 2),
            }
        if st.get("failed"):
            return {
                "status": "error",
                "task_id": task_id,
                "render_status": st.get("render_status") or "fail",
                "complete": False,
                "message": st.get("error_message") or f"Kie.ai render ended with status '{st.get('render_status')}'.",
                "polls": polls,
                "elapsed_seconds": round(time.time() - started, 2),
            }
        elapsed = time.time() - started
        if elapsed >= max_wait:
            return {
                "status": "error",
                "task_id": task_id,
                "render_status": st.get("render_status") or "generating",
                "complete": False,
                "message": f"Timed out waiting for Kie.ai video render after {int(elapsed)}s (last status: {st.get('render_status')}).",
                "polls": polls,
                "elapsed_seconds": round(elapsed, 2),
            }
        time.sleep(min(poll_interval, max(0.2, max_wait - elapsed)))


def kie_extend_sequence_sync(body: Dict[str, Any]) -> Dict[str, Any]:
    """Runs 1 or 2 sequential Kie.ai Veo 3.1 Lite extensions starting from an already-completed Part 1 task.
    Returns the final task_id, video_url, has_full_stitched, clip_urls, and needs_ffmpeg_stitch."""
    current_task_id = str(body.get("task_id") or body.get("taskId") or "").strip()
    if not current_task_id:
        return {"status": "error", "message": "Missing Part 1 'task_id' for Kie.ai Veo extension sequence."}

    raw_prompts = body.get("extend_prompts") or body.get("prompts")
    extend_prompts: List[str] = []
    if isinstance(raw_prompts, list):
        extend_prompts = [str(p or "").strip() for p in raw_prompts if str(p or "").strip()][:2]
    if not extend_prompts:
        single_p = str(body.get("prompt") or "").strip()
        if single_p:
            extend_prompts = [single_p]
    if not extend_prompts:
        return {"status": "error", "message": "Missing continuation prompt(s) for Kie.ai Veo extension."}

    prev_url = str(body.get("previous_video_url") or "").strip()
    clip_urls: List[str] = [prev_url] if prev_url.startswith(("http://", "https://")) else []
    poll_interval = float(body.get("poll_interval_seconds") or 6.0)
    max_wait = float(body.get("max_wait_seconds") or 480.0)

    started = time.time()
    step_results: List[Dict[str, Any]] = []
    last_video_url = prev_url
    last_has_full = False

    for idx, ext_prompt in enumerate(extend_prompts):
        ext_res = kie_extend_veo_video_sync({
            "task_id": current_task_id,
            "prompt": ext_prompt,
            "extend_tier": "lite",
        })
        if ext_res.get("status") != "success":
            return {
                "status": "error",
                "http_status": ext_res.get("http_status") or 400,
                "failed_step": idx + 1,
                "message": f"Kie.ai extend step {idx + 1}/{len(extend_prompts)} failed to submit: {ext_res.get('message')}",
                "steps": step_results,
            }
        next_task_id = str(ext_res.get("task_id") or "")
        wait_res = kie_wait_for_task_sync({
            "task_id": next_task_id,
            "previous_video_urls": clip_urls,
            "poll_interval_seconds": poll_interval,
            "max_wait_seconds": max_wait,
        })
        if wait_res.get("status") != "success":
            return {
                "status": "error",
                "http_status": 502,
                "failed_step": idx + 1,
                "task_id": next_task_id,
                "message": f"Kie.ai extend step {idx + 1}/{len(extend_prompts)} render failed: {wait_res.get('message')}",
                "steps": step_results,
            }
        current_task_id = next_task_id
        last_video_url = str(wait_res.get("video_url") or "")
        last_has_full = bool(wait_res.get("has_full_stitched"))
        if last_video_url and (not clip_urls or clip_urls[-1] != last_video_url):
            clip_urls.append(last_video_url)
        step_results.append({
            "step": idx + 1,
            "task_id": next_task_id,
            "video_url": last_video_url,
            "has_full_stitched": last_has_full,
            "elapsed_seconds": wait_res.get("elapsed_seconds"),
        })

    needs_ffmpeg_stitch = (not last_has_full) and (len(clip_urls) >= 2)
    return {
        "status": "success",
        "task_id": current_task_id,
        "video_url": last_video_url,
        "download_url": last_video_url,
        "has_full_stitched": last_has_full,
        "clip_urls": clip_urls,
        "download_urls": clip_urls,
        "extend_steps_completed": len(step_results),
        "total_duration_seconds": (1 + len(step_results)) * 8,
        "needs_ffmpeg_stitch": needs_ffmpeg_stitch,
        "steps": step_results,
        "elapsed_seconds": round(time.time() - started, 2),
    }
