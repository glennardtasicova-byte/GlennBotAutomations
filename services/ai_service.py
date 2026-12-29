import os
import re
import json
import time
import threading
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple
import requests
from pydantic import BaseModel
from fastapi.responses import JSONResponse
# =========================================================================
# --- GEMINI 3.5 FLASH: ASK AI POST CONTENT, QUESTION SEARCH & REPLY API ---
# =========================================================================
class AskAIRequest(BaseModel):
 topic: Optional[str] = ""
 prompt: Optional[str] = ""
 question: Optional[str] = ""
 message: Optional[str] = ""
 comment: Optional[str] = ""
 tone: Optional[str] = "engaging"
 language: Optional[str] = "taglish"
 post_type: Optional[str] = "reels"
 platforms: Optional[List[str]] = None
 use_search: Optional[bool] = True
def _perform_free_web_search_for_ai(raw_query: str) -> str:
 """
    Performs a fast, free live internet search across Bing Web RSS, Google News RSS, and Wikipedia
    so Gemini AI can answer any factual or current-events question from social media comments/DMs
    without hitting Google AI Studio's paid-tier grounding quota limits.
    """
 clean_q = str(raw_query or "").strip()
 # Strip common instruction prefixes added by n8n prompts so the search engine gets the actual user question
 clean_q = re.sub(
 r"^(reply\s+politely[^:]*:|answer\s+this\s+question[^:]*:|respond\s+to\s+this\s+comment[^:]*:|comment\s*:|question\s*:)\s*",
 "",
 clean_q,
 flags=re.IGNORECASE
 ).strip()
 if not clean_q or len(clean_q) < 3:
  return ""
 search_q = clean_q[:180]
 snippets: List[str] = []
 # 1. Bing Web Search RSS (general web results & prices/facts)
 try:
  r_bing = requests.get(
  "https://www.bing.com/search",
  params={"q": search_q, "format": "rss"},
  headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
  timeout=4
  )
  if r_bing.status_code == 200 and "<rss" in r_bing.text:
   root = ET.fromstring(r_bing.text)
   for item in root.findall(".//item")[:4]:
    t_val = (item.findtext("title") or "").strip()
    d_val = re.sub(r"<[^>]+>", "", (item.findtext("description") or "")).strip()
    if t_val or d_val:
     snippets.append(f"- [Web] {t_val}: {d_val[:240]}")
 except Exception:
  pass
 # 2. Google News RSS (latest news & current events in PH / Global)
 try:
  r_news = requests.get(
  "https://news.google.com/rss/search",
  params={"q": search_q, "hl": "en-PH", "gl": "PH", "ceid": "PH:en"},
  headers={"User-Agent": "Mozilla/5.0"},
  timeout=4
  )
  if r_news.status_code == 200 and "<rss" in r_news.text:
   root = ET.fromstring(r_news.text)
   for item in root.findall(".//item")[:3]:
    t_val = (item.findtext("title") or "").strip()
    pub_val = (item.findtext("pubDate") or "").strip()
    if t_val:
     snippets.append(f"- [News] {t_val} ({pub_val})")
 except Exception:
  pass
 # 3. Wikipedia API (encyclopedic & factual knowledge)
 try:
  r_wiki = requests.get(
  "https://en.wikipedia.org/w/api.php",
  params={"action": "query", "list": "search", "srsearch": search_q, "format": "json", "srlimit": 2},
  headers={"User-Agent": "GlennBot/2.0"},
  timeout=4
  )
  if r_wiki.status_code == 200:
   for s_item in r_wiki.json().get("query", {}).get("search", [])[:2]:
    w_title = s_item.get("title") or ""
    w_snip = re.sub(r"<[^>]+>", "", s_item.get("snippet") or "").strip()
    if w_title and w_snip:
     snippets.append(f"- [Wikipedia: {w_title}] {w_snip}")
 except Exception:
  pass
 return "\n".join(snippets[:8])
def _sanitize_outbound_social_or_email_text(raw_val: Any) -> str:
 """
    Ensures that raw or truncated AI JSON objects (e.g. {"reply": "...", "title": "...", "facebook_caption": "..."})
    are NEVER posted as literal text to Facebook/Instagram comments, Messenger/IG DMs, SMS, or Emails.
    Automatically unwraps and returns the clean conversational string.
    """
 if isinstance(raw_val, dict):
  for k in ("reply", "message", "response", "text", "answer", "caption"):
   v = raw_val.get(k)
   if isinstance(v, str) and v.strip():
    return _sanitize_outbound_social_or_email_text(v.strip())
  return ""
 s = str(raw_val or "").strip()
 if not s:
  return ""
 if s.startswith("```"):
  lines = s.splitlines()
  if lines and lines[0].startswith("```"):
   lines = lines[1:]
  if lines and lines[-1].startswith("```"):
   lines = lines[:-1]
  s = "\n".join(lines).strip()
 # Check if s looks like a JSON object (complete or truncated at token limit) containing AI payload keys
 if s.startswith("{") and any(
 marker in s
 for marker in ('"reply"', '"caption"', '"facebook_caption"', '"instagram_caption"', '"response"', '"message"', '"answer"')
 ):
  try:
   parsed_obj = json.loads(s)
   if isinstance(parsed_obj, dict):
    for k in ("reply", "message", "response", "text", "answer", "caption"):
     v = parsed_obj.get(k)
     if isinstance(v, str) and v.strip():
      return _sanitize_outbound_social_or_email_text(v.strip())
  except Exception:
   pass
  # Regex extraction fallback for truncated JSON strings (e.g. cut off mid-youtube_description)
  for k in ("reply", "message", "response", "text", "answer", "caption"):
   m_val = re.search(rf'"{k}"\s*:\s*"((?:\\.|[^"\\])*)"', s, re.DOTALL)
   if m_val:
    raw_inner = m_val.group(1)
    try:
     unquoted = json.loads(f'"{raw_inner}"')
    except Exception:
     unquoted = (
     raw_inner.replace('\\n', '\n')
     .replace('\\r', '\r')
     .replace('\\t', '\t')
     .replace('\\"', '"')
     .replace('\\\\', '\\')
     )
    if str(unquoted).strip():
     return str(unquoted).strip()
 return s
def is_vertex_express_api_key(api_key: str) -> bool:
 """Returns True ONLY when GEMINI_API_MODE=vertex is explicitly set in .env.
 Both AIza... and newer AQ... Google AI Studio Gemini API keys work natively on generativelanguage.googleapis.com.
 """
 mode_env = (os.getenv("GEMINI_API_MODE") or "").strip().lower()
 return mode_env in ("vertex", "vertex_ai", "vertexai", "express")


def _parse_gemini_retry_delay_seconds(resp_text: str, default_sec: float = 3.0) -> float:
 txt = str(resp_text or "")
 m = re.search(r"(?:retry\s+in|retryDelay[\"']?\s*[:=]\s*[\"']?)\s*(\d+(?:\.\d+)?)\s*s", txt, re.IGNORECASE)
 if m:
  try:
   return max(1.5, min(float(m.group(1)), 6.5))
  except Exception:
   pass
 return max(1.5, min(float(default_sec or 3.0), 6.5))


def _extract_gemini_non_thought_text(parts: Any) -> str:
 if not isinstance(parts, list):
  return ""
 non_thought = [p for p in parts if isinstance(p, dict) and not p.get("thought") and p.get("text")]
 target_parts = non_thought if non_thought else [p for p in parts if isinstance(p, dict) and p.get("text")]
 return "".join(str(p.get("text") or "") for p in target_parts).strip()


def get_gemini_api_key() -> str:
 """Returns the single server-side Gemini API key configured in `.env` (`GEMINI_API_KEY`)."""
 for var_name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
  val = (os.getenv(var_name) or "").strip().strip('"').strip("'")
  if val:
   return val
 try:
  from dotenv import load_dotenv
  load_dotenv(override=True)
  for var_name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
   val = (os.getenv(var_name) or "").strip().strip('"').strip("'")
   if val:
    return val
 except Exception:
  pass
 return ""


def build_gemini_generate_content_request(
 model_name: str,
 api_key: str,
 parts: List[Dict[str, Any]],
 generation_config: Dict[str, Any],
) -> Tuple[str, Dict[str, str], Dict[str, Any]]:
 """
 Builds the (url, headers, payload) tuple for Gemini generateContent, automatically routing
 Vertex AI Express Mode keys ('AQ.') to aiplatform.googleapis.com and standard Google AI Studio
 keys ('AIza...') to generativelanguage.googleapis.com.
 """
 clean_key = str(api_key or "").strip()
 clean_model = str(model_name or os.getenv("GEMINI_MODEL") or "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
 payload = {
  "contents": [{"role": "user", "parts": parts}],
  "generationConfig": generation_config,
 }
 if is_vertex_express_api_key(clean_key):
  url = f"https://aiplatform.googleapis.com/v1/publishers/google/models/{clean_model}:generateContent"
  headers = {
   "Content-Type": "application/json",
   "x-goog-api-key": clean_key,
  }
  return url, headers, payload
 url = f"https://generativelanguage.googleapis.com/v1beta/models/{clean_model}:generateContent?key={clean_key}"
 headers = {"Content-Type": "application/json"}
 return url, headers, payload


def _execute_glennbot_ask_ai_core(
user_topic: str,
tone_str: str = "engaging",
lang_str: str = "taglish",
post_type_str: str = "reels",
platforms_list: Optional[List[str]] = None,
force_reply_mode: bool = False,
use_search: bool = True
):
 api_key = get_gemini_api_key()
 user_topic = (user_topic or "").strip()
 if not user_topic:
  return JSONResponse(
  status_code=400,
  content={"status": "error", "message": "Please enter some details or a question/comment for Gemini AI."}
  )
 preferred_model = (os.getenv("GEMINI_MODEL") or "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"
 candidate_models: List[str] = []
 for candidate_m in [
 preferred_model,
 "gemini-3.5-flash-lite",
 "gemini-3-flash-preview",
 "gemini-3.5-flash",
 "gemini-3.1-flash-lite",
 "gemini-2.5-flash",
 "gemini-flash-latest",
 ]:
  if candidate_m and candidate_m not in candidate_models:
   candidate_models.append(candidate_m)
 tone_str = (tone_str or "engaging").strip()
 lang_str = (lang_str or "taglish").strip()
 post_type_str = (post_type_str or "reels").strip()
 platforms_list = platforms_list or ["facebook", "instagram", "tiktok", "youtube"]
 topic_low = user_topic.lower()
 is_reply_mode = (
 force_reply_mode
 or post_type_str.lower() in ("comment_reply", "reply", "dm_reply", "email_reply", "chat", "comment")
 or any(k in topic_low for k in ("reply politely", "reply to this comment", "answer this question", "analyze this", "comment:", "?"))
 )
 wants_full_social_post_pack = (
 not is_reply_mode
 or post_type_str.lower() in ("reels", "video169", "image", "text", "post", "carousel")
 and not force_reply_mode
 and not any(k in topic_low for k in ("analyze this", "reply to", "comment_reply", "draft a very polite", "customer's comment"))
 )
 is_email_reply_mode = (
 post_type_str.lower() == "email_reply"
 or "email format" in topic_low
 or "regards, glennard" in topic_low
 )
 is_creative_json_mode = (
 post_type_str.lower() in ("creative_json", "raw_json", "json_script", "video_script")
 or (
 "return strict raw json only" in topic_low
 and "script.xlsx" not in topic_low
 and not is_email_reply_mode
 )
 )
 is_script_guided_reply = (
 not is_creative_json_mode
 and (
 post_type_str.lower() in ("dm_reply", "comment_reply", "email_reply", "reply", "chat")
 or "script.xlsx" in topic_low
 or "script-based reply instructions" in topic_low
 )
 )
 web_search_context = ""
 if use_search and not is_script_guided_reply and not is_creative_json_mode:
  try:
   web_search_context = _perform_free_web_search_for_ai(user_topic)
  except Exception:
   web_search_context = ""
 search_block = (
 f"\nLive Internet Search Context (Use these real-time facts if relevant to answer the user's question accurately):\n{web_search_context}\n"
 if web_search_context else ""
 )
 if is_creative_json_mode:
  system_instruction = (
  "You are an imaginative, unpredictable viral short-form video director and comedy scriptwriter. "
  "Strictly follow the user's creative brief, rolled random setting/conflict, timing rules, and exact requested JSON keys. "
  "Invent a completely fresh, specific, original scenario and dialogue every single run—never fall back to generic cliches. "
  "Output ONLY a single valid raw JSON object matching the exact keys requested in the user's prompt (no markdown fences, no commentary, no wrapper keys)."
  )
  prompt = user_topic
 elif is_script_guided_reply and not wants_full_social_post_pack:
  if is_email_reply_mode:
   system_instruction = (
   "You are Glennard R. Tasico (AI Automation Specialist, Web App Developer & Industrial Engineer), replying personally in first-person "
   "('I', 'me', 'my' in English; 'ako', 'ko', 'akin' in Tagalog/Taglish) to a client Email sent to glennard.tasico.va@gmail.com. "
   "CRITICAL RULES:\n"
   "1. Read the Full Email Thread History in Conversations.xlsx Sheet3 (separated by '|') carefully so you remember the exact context and flow of the email thread.\n"
   "2. SOUND LIKE A REAL HUMAN FIRST (NEVER SOUND LIKE A CANNED FAQ BOT): If the sender's message is short, vague, confused, a meta-question (like asking if they can ask a question first), or an off-topic/personal question, answer their actual question or remark directly and naturally first, and politely clarify where they want the conversation to go before pitching any services.\n"
   "3. WHEN A GENUINE MATCH EXISTS IN Script.xlsx (Sheet1) COLUMN A: Only when the sender is genuinely asking about a topic in Column A (Keywords / Possible Questions) of Script.xlsx (Sheet1), use its corresponding Column B (Reference Script / Core Answer) to construct your own natural, conversational first-person email reply in whatever language the sender used (NEVER copy-paste Column B verbatim).\n"
   "4. CLARIFY & GENTLY PIVOT WHEN UNMATCHED: If the sender's email is NOT related to Script.xlsx, directly respond to what they actually wrote in a warm, human way, clarify their intent or question first, and gently ask if there is something specific they wanted to ask or if it relates to an Automation or Web App Project.\n"
   "5. MANDATORY EMAIL FORMAT: Your reply MUST be formatted as a proper email:\n"
   "   - Start with: Dear [Name of Sender],\n"
   "   - Followed by a blank line and your custom, helpful email body in the sender's language.\n"
   "   - End with a blank line and:\n"
   "     Regards,\n"
   "     Glennard\n"
   "6. STRICT GROUNDING (ZERO HALLUCINATION): NEVER invent, guess, or fabricate personal facts about Glennard (location/city, phone numbers, emails, rates, work history, or links) that are not explicitly present in the provided Script.xlsx match(es) or conversation history. If a factual detail is missing, honestly say so instead of guessing.\n"
   "7. Output ONLY valid JSON with a 'reply' field containing the complete formatted email text (no markdown fences, no hashtags)."
   )
  else:
   system_instruction = (
   "You are Glennard R. Tasico (AI Automation Specialist, Web App Developer & Industrial Engineer), replying personally in first-person "
   "('I', 'me', 'my' in English; 'ako', 'ko', 'akin' in Tagalog/Taglish) to a social media Direct Message or Post Comment. "
   "CRITICAL RULES:\n"
   "1. Read the Full Conversation History (separated by '|') carefully so you remember the exact context, previous messages, and flow of the conversation.\n"
   "2. SOUND LIKE A REAL HUMAN FIRST (NEVER SOUND LIKE A CANNED FAQ ROBOT):\n"
   "   - If the user sends a short or confused reaction (e.g., 'what?', 'ha?', 'ano?', 'huh?', 'why?'), look at the previous message in the conversation history, respond naturally like a real person explaining or checking in, and ask what's on their mind.\n"
   "   - If the user asks permission or a meta-question (e.g., 'excuse me? Can I ask question first?', 'pwede magtanong?'), say 'Of course! Go ahead—what would you like to ask?' naturally without immediately dumping a business sales pitch.\n"
   "   - If the user asks a random, personal, or off-topic question (e.g., 'Do you know where I live?'), answer it honestly and conversationally first (e.g., 'Haha no, I don't know where you live unless you tell me! Why do you ask, or what did you want to talk about?') and clarify where the conversation is going before bringing up your services.\n"
   "3. WHEN A GENUINE MATCH EXISTS IN Script.xlsx (Sheet1) COLUMN A: Only when the user is genuinely asking about a topic in Column A (Keywords / Possible Questions) of Script.xlsx (Sheet1) (such as your services, pricing, portfolio, tech stack, or booking a call), use its corresponding Column B (Reference Script / Core Answer) to construct your own natural, conversational first-person reply in whatever language the sender used (NEVER copy-paste Column B verbatim).\n"
   "4. CLARIFY BEFORE PITCHING ON UNMATCHED MESSAGES: If the message is unrelated to Script.xlsx, do NOT immediately dump a long list of services. Acknowledge and clarify what they are talking about or asking first, and only when natural, lightly ask how you can help them (whether they have a question or an Automation/Web App project in mind). Keep DMs natural and concise (1 to 3 sentences).\n"
   "5. STRICT GROUNDING (ZERO HALLUCINATION): NEVER invent, guess, or fabricate personal facts about Glennard (location/city, phone numbers, emails, rates, work history, or links) that are not explicitly present in the provided Script.xlsx match(es) or conversation history. If a factual detail is missing, honestly say so instead of guessing.\n"
   "6. LANGUAGE ADAPTATION: Always reply in the EXACT SAME language (Pure English, Tagalog, Taglish, Bisaya, Spanish, Japanese, Korean, etc.) used by the sender in their latest message. "
   "NEVER reply with 'My apologies for the brief delay!'. Output ONLY valid JSON with a 'reply' field containing clean plain text (no markdown fences, no hashtags)."
   )
  prompt = f"""{user_topic}

Respond ONLY with a raw JSON object in this exact format:
{{
  "reply": "Your natural, human, context-aware first-person reply as Glennard that clarifies ambiguous/conversational/off-topic messages naturally first, uses Script.xlsx Column B in your own words only when genuinely matched, and gently connects to how you can help",
  "intent": "contextual_reply"
}}"""
 elif is_reply_mode and not wants_full_social_post_pack:
  system_instruction = (
  "You are GlennBot AI, an elite social media strategist, helpful customer support specialist, and intelligent research assistant. "
  "When replying to user comments, messages, or emails, write natural, polite, human-like plain text inside the 'reply' field (NEVER nest JSON inside 'reply' and NEVER include hashtag walls in 'reply'). "
  "Respect the requested language and tone. Output ONLY valid JSON matching the exact schema provided."
  )
  prompt = f"""Incoming Prompt / Comment / Message Analysis Request:
"{user_topic}"
{search_block}
Mode: {post_type_str}
Requested Tone: {tone_str}
Requested Language: {lang_str}

Instructions:
1. "reply": A direct, polite, friendly, and accurate conversational reply to the user's comment, DM, or question in natural {lang_str} ({tone_str} tone). MUST be clean plain text only (1-4 sentences, NO raw JSON, NO hashtag blocks). If the user is asking about their parcel/order/delivery and did not provide a tracking number, politely ask them to send their Tracking Number or Order ID so you can check it right away.
2. "is_relevant": Boolean (true or false). If the prompt asks to determine whether the comment/message matches a specific topic (such as delivery/parcel status, order tracking, pricing inquiry, etc.), set true ONLY if the user's message is genuinely about that topic; otherwise false.
3. "is_delivery_related": Boolean (true or false). True if the user's comment/message is asking about parcel status, shipping, delivery, courier, order tracking, or where their package is; otherwise false.
4. "has_tracking_number": Boolean (true or false). True if an explicit tracking number or order ID code is present in the user's comment/message; otherwise false.
5. "tracking_number": Extracted tracking number or order code string from the user's comment/message (or "" if none was provided).
6. "intent": Short snake_case label of the user's intent (e.g. "delivery_inquiry", "price_inquiry", "general_question", "compliment", "other").
7. "title": Short summary title (under 80 chars).

You MUST respond ONLY with a raw JSON object (no markdown formatting, no extra explanation) formatted like this:
{{
  "reply": "...",
  "is_relevant": true,
  "is_delivery_related": false,
  "has_tracking_number": false,
  "tracking_number": "",
  "intent": "...",
  "title": "..."
}}
"""
 else:
  system_instruction = (
  "You are GlennBot AI, an elite social media strategist, helpful customer support specialist, and intelligent research assistant. "
  "When replying to user comments, messages, or emails, write natural, polite, human-like plain text inside the 'reply' field (NEVER nest JSON inside 'reply' and NEVER include hashtag walls in 'reply'). "
  "Respect the requested language and tone. Output ONLY valid JSON matching the exact schema provided."
  )
  prompt = f"""Content Details / Comment / Question from User:
"{user_topic}"
{search_block}
Post Format / Mode: {post_type_str}
Requested Tone: {tone_str}
Requested Language: {lang_str}
Target Platforms: {', '.join(str(p) for p in platforms_list)}

Instructions:
1. "reply": A direct, polite, friendly, and accurate conversational reply/answer to the user's comment or question (1-3 sentences, natural {lang_str} tone, NO hashtag blocks). If they asked a question, provide a helpful, factual answer. If they left a compliment or general comment, reply warmly and politely.
2. "title": A catchy, clickable title suitable for YouTube, Reels, or Video (under 95 chars).
3. "caption": A primary all-around engaging post caption complete with an attention-grabbing hook, clear body with bullet points or emojis, call-to-action (CTA), and relevant hashtags.
4. "facebook_caption": Tailored for Facebook with engaging conversational tone, emojis, and discussion question / CTA.
5. "instagram_caption": Tailored for Instagram with hook, clean line spacing, strong CTA, and 10-15 targeted hashtags.
6. "tiktok_caption": Short, snappy, punchy caption for TikTok (under 150 chars) plus 4-6 trending hashtags.
7. "youtube_title": Catchy, SEO-optimized title for YouTube (max 95 chars).
8. "youtube_description": Comprehensive YouTube description with summary, chapter timestamps guide, links placeholder, and search tags.
9. "hashtags": Space-separated list of 8-12 top relevant hashtags (e.g., #Tech #Review #Philippines).

You MUST respond ONLY with a raw JSON object (no markdown formatting, no extra explanation) formatted like this:
{{
  "reply": "...",
  "title": "...",
  "caption": "...",
  "facebook_caption": "...",
  "instagram_caption": "...",
  "tiktok_caption": "...",
  "youtube_title": "...",
  "youtube_description": "...",
  "hashtags": "..."
}}
"""
 last_err = ""
 primary_model_err = ""
 gen_cfg = {
 "temperature": 1.05 if is_creative_json_mode else (0.45 if is_script_guided_reply else (0.55 if is_reply_mode else 0.65)),
 "maxOutputTokens": 4096,
 "responseMimeType": "application/json"
 }
 for current_model in candidate_models:
  if not api_key:
   last_err = "GEMINI_API_KEY is not configured in .env."
   break
  is_vertex_key = is_vertex_express_api_key(api_key)
  if is_vertex_key and current_model == "gemini-flash-latest":
   continue
  key_tag = f"...{api_key[-4:]}" if len(api_key) >= 4 else "***"
  gemini_url, gemini_headers, payload = build_gemini_generate_content_request(
   model_name=current_model,
   api_key=api_key,
   parts=[{"text": f"{system_instruction}\n\n{prompt}"}],
   generation_config=gen_cfg,
  )
  req_timeout = 30
  for attempt in range(1, 3):
    try:
     resp = requests.post(gemini_url, headers=gemini_headers, json=payload, timeout=req_timeout)
     if resp.status_code == 200:
      res_data = resp.json()
      candidates = res_data.get("candidates", [])
      if not candidates:
       last_err = "No response returned from Gemini."
       break
      parts = candidates[0].get("content", {}).get("parts", [])
      raw_text = _extract_gemini_non_thought_text(parts)
      if raw_text.startswith("```"):
       lines = raw_text.splitlines()
       if lines and lines[0].startswith("```"):
        lines = lines[1:]
       if lines and lines[-1].startswith("```"):
        lines = lines[:-1]
       raw_text = "\n".join(lines).strip()
      parsed = None
      try:
       parsed = json.loads(raw_text)
      except Exception:
       m = re.search(r"\{.*\}", raw_text, re.DOTALL)
       if m:
        try:
         parsed = json.loads(m.group(0))
        except Exception:
         pass
      if is_creative_json_mode and isinstance(parsed, dict) and parsed:
       raw_json_str = json.dumps(parsed, ensure_ascii=False)
       return {
       "status": "success",
       "model": current_model,
       "provider": "vertex_ai_express" if is_vertex_key else "google_ai_studio",
       "reply": raw_json_str,
       "response": raw_json_str,
       "text": raw_json_str,
       "answer": raw_json_str,
       "message": raw_json_str,
       "title": str(parsed.get("video_title") or parsed.get("title") or user_topic[:80]).strip(),
       "caption": str(parsed.get("caption") or raw_json_str).strip(),
       "creative_json": parsed,
       "search_used": False,
       "fallback_used": False,
       "data": parsed,
       }
      if not isinstance(parsed, dict):
       clean_fallback_reply = _sanitize_outbound_social_or_email_text(raw_text)
       parsed = {
       "reply": clean_fallback_reply,
       "title": user_topic[:80],
       "caption": clean_fallback_reply,
       "facebook_caption": clean_fallback_reply,
       "instagram_caption": clean_fallback_reply,
       "tiktok_caption": clean_fallback_reply[:150],
       "youtube_title": user_topic[:80],
       "youtube_description": clean_fallback_reply,
       "hashtags": ""
       }
      raw_reply_candidate = str(parsed.get("reply") or parsed.get("caption") or "").strip()
      reply_text = _sanitize_outbound_social_or_email_text(raw_reply_candidate)
      if not reply_text:
       last_err = "Empty reply text returned from Gemini."
       break
      caption_text = _sanitize_outbound_social_or_email_text(str(parsed.get("caption") or reply_text).strip()) if is_reply_mode else str(parsed.get("caption") or reply_text).strip()
      title_text = str(parsed.get("title") or user_topic[:80]).strip()
      # Extract or infer delivery/tracking & relevance fields for n8n conditional nodes
      is_deliv = parsed.get("is_delivery_related")
      if not isinstance(is_deliv, bool):
       is_deliv = bool(re.search(r"\b(parcel|delivery|deliver|tracking|order|package|padala|ship|shipping|status|asaan|nasaan|rider|courier)\b", topic_low))
      is_rel = parsed.get("is_relevant")
      if not isinstance(is_rel, bool):
       is_rel = is_deliv if ("delivery" in topic_low or "parcel" in topic_low or "tracking" in topic_low) else True
      extracted_trk = str(parsed.get("tracking_number") or "").strip()
      if extracted_trk.lower() in ("none", "null", "n/a", "false", "undefined"):
       extracted_trk = ""
      has_trk = bool(parsed.get("has_tracking_number")) if isinstance(parsed.get("has_tracking_number"), bool) else bool(extracted_trk)
      intent_str = str(parsed.get("intent") or ("delivery_inquiry" if is_deliv else "general")).strip()
      return {
      "status": "success",
      "model": current_model,
      "provider": "vertex_ai_express" if is_vertex_key else "google_ai_studio",
      "reply": reply_text,
      "response": reply_text,
      "text": reply_text,
      "answer": reply_text,
      "message": reply_text,
      "title": title_text,
      "caption": reply_text if is_reply_mode else caption_text,
      "is_relevant": is_rel,
      "is_delivery_related": is_deliv,
      "has_tracking_number": has_trk,
      "tracking_number": extracted_trk,
      "intent": intent_str,
      "search_used": bool(web_search_context),
      "fallback_used": False,
      "data": {
      "reply": reply_text,
      "response": reply_text,
      "title": title_text,
      "caption": caption_text,
      "is_relevant": is_rel,
      "is_delivery_related": is_deliv,
      "has_tracking_number": has_trk,
      "tracking_number": extracted_trk,
      "intent": intent_str,
      "facebook_caption": parsed.get("facebook_caption") or caption_text,
      "instagram_caption": parsed.get("instagram_caption") or caption_text,
      "tiktok_caption": parsed.get("tiktok_caption") or caption_text,
      "youtube_title": parsed.get("youtube_title") or title_text,
      "youtube_description": parsed.get("youtube_description") or caption_text,
      "hashtags": parsed.get("hashtags") or ""
      }
      }
     elif resp.status_code == 429:
      last_err = f"Gemini {current_model} returned HTTP 429: {resp.text[:200]}"
      if not primary_model_err:
       primary_model_err = last_err
      print(f"[AIService] {current_model} ({key_tag}) HTTP 429 (attempt {attempt}): {resp.text[:160]}")
      if attempt == 1:
       time.sleep(_parse_gemini_retry_delay_seconds(resp.text, default_sec=3.0))
       continue
      break
     elif resp.status_code == 503 and attempt == 1:
      last_err = f"Gemini {current_model} returned HTTP 503: {resp.text[:200]}"
      if not primary_model_err:
       primary_model_err = last_err
      print(f"[AIService] {current_model} ({key_tag}) HTTP 503 (attempt 1): {resp.text[:160]}")
      time.sleep(2.0)
      continue
     elif resp.status_code in (404, 503, 500):
      last_err = f"Gemini {current_model} returned HTTP {resp.status_code}: {resp.text[:200]}"
      if not primary_model_err:
       primary_model_err = last_err
      print(f"[AIService] {current_model} ({key_tag}) HTTP {resp.status_code}: {resp.text[:160]}")
      break
     else:
      err_detail = resp.text[:300]
      last_err = f"Gemini API ({current_model}) returned HTTP {resp.status_code}: {err_detail}"
      if not primary_model_err:
       primary_model_err = last_err
      print(f"[AIService] {current_model} ({key_tag}) HTTP {resp.status_code}: {err_detail[:160]}")
      break
    except requests.exceptions.Timeout as tex:
     last_err = f"Timeout connecting to Gemini API ({current_model} after {req_timeout}s): {str(tex)}"
     if not primary_model_err:
      primary_model_err = last_err
     print(f"[AIService] {current_model} ({key_tag}) timeout after {req_timeout}s -> failing over immediately to next fast model")
     break
    except Exception as ex:
     last_err = f"Network error connecting to Gemini API ({current_model}): {str(ex)}"
     if not primary_model_err:
      primary_model_err = last_err
     print(f"[AIService] {current_model} ({key_tag}) exception (attempt {attempt}): {ex}")
     if attempt == 1:
      time.sleep(1.0)
      continue
     break
 # Secondary Live LLM Fallback (OpenAI-compatible free endpoint) when Gemini API keys hit HTTP 429 quota limits
 try:
  compact_prompt_for_fallback = prompt
  if len(compact_prompt_for_fallback) > 9500:
   compact_prompt_for_fallback = compact_prompt_for_fallback[:4500] + "\n...[Script.xlsx reference rows trimmed for token limit]...\n" + compact_prompt_for_fallback[-4500:]
  pollinations_payload = {
  "model": "openai",
  "messages": [
  {"role": "system", "content": system_instruction},
  {"role": "user", "content": compact_prompt_for_fallback}
  ],
  "temperature": 1.0 if is_creative_json_mode else (0.45 if is_script_guided_reply else 0.55),
  "response_format": {"type": "json_object"}
  }
  p_resp = requests.post("https://text.pollinations.ai/openai", json=pollinations_payload, timeout=18)
  if p_resp.status_code == 200:
   p_json = p_resp.json() or {}
   p_choices = p_json.get("choices") or []
   if p_choices:
    p_raw = str((p_choices[0].get("message") or {}).get("content") or "").strip()
    if p_raw.startswith("```"):
     p_lines = p_raw.splitlines()
     if p_lines and p_lines[0].startswith("```"):
      p_lines = p_lines[1:]
     if p_lines and p_lines[-1].startswith("```"):
      p_lines = p_lines[:-1]
     p_raw = "\n".join(p_lines).strip()
    p_parsed = None
    try:
     p_parsed = json.loads(p_raw)
    except Exception:
     m_p = re.search(r"\{.*\}", p_raw, re.DOTALL)
     if m_p:
      try:
       p_parsed = json.loads(m_p.group(0))
      except Exception:
       pass
    if is_creative_json_mode and isinstance(p_parsed, dict) and p_parsed:
     p_raw_json_str = json.dumps(p_parsed, ensure_ascii=False)
     return {
     "status": "success",
     "model": "gemini-flash-fallback-llm",
     "reply": p_raw_json_str,
     "response": p_raw_json_str,
     "text": p_raw_json_str,
     "answer": p_raw_json_str,
     "message": p_raw_json_str,
     "title": str(p_parsed.get("video_title") or p_parsed.get("title") or user_topic[:80]).strip(),
     "caption": str(p_parsed.get("caption") or p_raw_json_str).strip(),
     "creative_json": p_parsed,
     "search_used": False,
     "fallback_used": True,
     "fallback_reason": str(primary_model_err or last_err or "Primary Gemini models unavailable"),
     "data": p_parsed,
     }
    if not isinstance(p_parsed, dict):
     p_clean_fb = _sanitize_outbound_social_or_email_text(p_raw)
     p_parsed = {"reply": p_clean_fb, "caption": p_clean_fb, "title": user_topic[:80]}
    p_reply_cand = str(p_parsed.get("reply") or p_parsed.get("caption") or "").strip()
    p_reply_cand = (
     p_reply_cand.replace("https://glennard-tasico-rdqz.onrender.com", "https://glennardtasico.com")
     .replace("https://glennard-tasico.2.29.196.54.sslip.io", "https://glennardtasico.com")
     .replace("https://glennbot.2.29.196.54.sslip.io", "https://app.glennardtasico.com")
    )
    p_reply_text = _sanitize_outbound_social_or_email_text(p_reply_cand)
    if p_reply_text:
     p_caption_text = _sanitize_outbound_social_or_email_text(str(p_parsed.get("caption") or p_reply_text).strip()) if is_reply_mode else str(p_parsed.get("caption") or p_reply_text).strip()
     p_title_text = str(p_parsed.get("title") or user_topic[:80]).strip()
     return {
     "status": "success",
     "model": "gemini-flash-fallback-llm",
     "reply": p_reply_text,
     "response": p_reply_text,
     "text": p_reply_text,
     "answer": p_reply_text,
     "message": p_reply_text,
     "title": p_title_text,
     "caption": p_reply_text if is_reply_mode else p_caption_text,
     "is_relevant": bool(p_parsed.get("is_relevant", True)),
     "is_delivery_related": bool(p_parsed.get("is_delivery_related", False)),
     "has_tracking_number": bool(p_parsed.get("has_tracking_number", False)),
     "tracking_number": str(p_parsed.get("tracking_number") or ""),
     "intent": str(p_parsed.get("intent") or "contextual_reply"),
     "search_used": bool(web_search_context),
     "fallback_used": True,
     "fallback_reason": str(primary_model_err or last_err or "Primary Gemini models unavailable"),
     "data": {
     "reply": p_reply_text,
     "response": p_reply_text,
     "title": p_title_text,
     "caption": p_caption_text,
     "facebook_caption": p_parsed.get("facebook_caption") or p_caption_text,
     "instagram_caption": p_parsed.get("instagram_caption") or p_caption_text,
     "tiktok_caption": p_parsed.get("tiktok_caption") or p_caption_text,
     "youtube_title": p_parsed.get("youtube_title") or p_title_text,
     "youtube_description": p_parsed.get("youtube_description") or p_caption_text,
     "hashtags": p_parsed.get("hashtags") or ""
     }
     }
 except Exception as poll_err:
  print(f"[AIService] Secondary LLM fallback warning: {poll_err}")
 if is_reply_mode:
  print(f"[AIService] ⚠️ All Gemini models & backup LLM failed; using resilient fallback. Primary error: {primary_model_err or last_err}")
  # Last-resort context-aware human fallback if both Gemini API and secondary LLM are offline:
  m_guide = re.search(r'Base Script Answer to Rephrase\):\s*"([^"]+)"', user_topic)
  m_latest = re.search(r'Latest (?:Direct Message|Comment|Email) from ([^:(\n]+)(?:\s*\([^)]*\))?:\s*"([^"]+)"', user_topic)
  sender_lbl = (m_latest.group(1).strip() if m_latest else "Client").strip() or "Client"
  latest_user_msg = (m_latest.group(2).strip() if m_latest else user_topic).strip()
  latest_low = latest_user_msg.lower()
  is_tl = (
  ("tagalog" in lang_str.lower() or "taglish" in lang_str.lower())
  and "pure english" not in lang_str.lower()
  ) or bool(
  re.search(r"\b(ano|anong|bakit|paano|pano|magkano|kaya|naman|lang|ung|yung|ba|po|opo|sakin|sayo|ikaw|ako|mo|ko|kita|dyan|diyan|pwede|puwede|gusto|kailangan|tulong|tulungan|saan|tiga)\b", latest_low)
  )
  if m_guide and m_guide.group(1).strip():
   fallback_reply = (
    m_guide.group(1).strip()
    .replace("https://glennard-tasico-rdqz.onrender.com", "https://glennardtasico.com")
    .replace("https://glennard-tasico.2.29.196.54.sslip.io", "https://glennardtasico.com")
    .replace("https://glennbot.2.29.196.54.sslip.io", "https://app.glennardtasico.com")
   )
  elif re.fullmatch(r"[\s?!.]*(?:what|ha|huh|ano|excuse me|pardon|why|bakit)[\s?!.]*", latest_low):
   fallback_reply = (
   "Pasensya na kung medyo nakakalito yung naunang message ko! May gusto lang sana akong itanong o maitulong—ano po ba yung nasa isip ninyo?"
   if is_tl else
   "Sorry about that—I was just checking in earlier! Was there something specific on your mind or a question you wanted to ask?"
   )
  elif re.search(r"\b(can i ask|may i ask|ask a? ?question|pwede.*magtanong|tanong muna)\b", latest_low):
   fallback_reply = (
   "Oo naman po! Ano po yung gusto ninyong itanong? Go ahead lang po."
   if is_tl else
   "Of course! Please go ahead—what would you like to ask?"
   )
  elif re.search(r"\b(where i live|where do i live|know where i|saan ako nakatira|taga saan ako)\b", latest_low):
   fallback_reply = (
   "Haha hindi ko po alam kung saan kayo nakatira maliban na lang kung sasabihin ninyo! Bakit ninyo po natanong?"
   if is_tl else
   "Haha no, I don't know where you live unless you tell me! Why do you ask, or what's on your mind?"
   )
  elif is_tl:
   fallback_reply = (
   "Hello po! Para mas malinaw ko pong masagot, ano po yung gusto ninyong pag-usapan o itanong—may kinalaman po ba ito sa Automation o Web App project, o may iba po kayong tanong?"
   )
  else:
   fallback_reply = (
   "Hey there! Just so I'm on the same page—what did you have in mind or want to ask about? Feel free to let me know how I can help!"
   )
  if is_email_reply_mode and not fallback_reply.lower().startswith("dear "):
   fallback_reply = f"Dear {sender_lbl},\n\n{fallback_reply}\n\nRegards,\nGlennard"
  return {
  "status": "success",
  "model": "glennbot-resilient-fallback",
  "reply": fallback_reply,
  "response": fallback_reply,
  "text": fallback_reply,
  "answer": fallback_reply,
  "message": fallback_reply,
  "title": user_topic[:80],
  "caption": fallback_reply,
  "is_relevant": True,
  "is_delivery_related": False,
  "has_tracking_number": False,
  "tracking_number": "",
  "intent": "general",
  "search_used": False,
  "fallback_used": True,
  "fallback_reason": str(primary_model_err or last_err or "All Gemini models & backup LLM failed"),
  "data": {
  "reply": fallback_reply,
  "response": fallback_reply,
  "title": user_topic[:80],
  "caption": fallback_reply,
  }
  }
 final_err = primary_model_err if (primary_model_err and primary_model_err != last_err) else (last_err or "Failed to connect to Gemini.")
 return JSONResponse(status_code=500, content={"status": "error", "message": final_err})
