/*
 * JpAi - a small, self-contained AI subtitle translator for PotPlayer.
 *
 * Japanese speech/subtitles -> natural Simplified Chinese.
 * Uses any OpenAI-compatible /chat/completions endpoint.
 * Default: DeepSeek (deepseek-chat).
 *
 * No dependencies, no external executable. The only network destination is
 * the endpoint configured in PotPlayer's account settings.
 */

// ---------------------------------------------------------------------------
// Plugin identity
// ---------------------------------------------------------------------------

string GetTitle()
{
	return "{$CP949=AI 일본어 자막 번역$}{$CP950=AI 日文字幕翻譯$}{$CP936=AI 日语字幕翻译（DeepSeek）$}{$CP0=AI Japanese Subtitle Translator$}";
}

string GetVersion()
{
	return "1.0.1";
}

string GetDesc()
{
	return "日语语音字幕 → 简体中文。通过 DeepSeek 或其他 OpenAI 兼容接口进行 AI 翻译；支持上下文和缓存。";
}

string GetLoginTitle()
{
	return "AI 日语字幕翻译 - DeepSeek / OpenAI 兼容接口";
}

string GetLoginDesc()
{
	return "第一栏：模型名；留空使用 deepseek-chat。使用其他 OpenAI 兼容服务时，可填“模型名|完整接口地址”。\n第二栏：API Key（输入时会被隐藏）。DeepSeek 密钥可在 platform.deepseek.com 创建。\n点击确定后会发送一次极小的连接测试，成功才会保存配置。";
}

string GetUserText()
{
	return "模型名（留空=deepseek-chat；自定义可填 模型名|接口地址）";
}

string GetPasswordText()
{
	return "API Key（仅保存在本机 PotPlayer 设置中）";
}

// ---------------------------------------------------------------------------
// Configuration (persisted by PotPlayer via HostSaveString/HostLoadString)
// ---------------------------------------------------------------------------

string DEFAULT_MODEL = "deepseek-chat";
string DEFAULT_ENDPOINT = "https://api.deepseek.com/v1/chat/completions";
string USER_AGENT = "PotPlayer-JpAiTranslator/1.0";

const string K_MODEL = "jpai_model_v1";
const string K_ENDPOINT = "jpai_endpoint_v1";
const string K_KEY = "jpai_key_v1";

string g_model = DEFAULT_MODEL;
string g_endpoint = DEFAULT_ENDPOINT;
string g_key = "";

const uint CONTEXT_PAIRS = 4;
const uint CACHE_LIMIT = 96;
const uint FAIL_COOLDOWN_MS = 15000;

array<string> g_hist_src;
array<string> g_hist_dst;
array<string> g_cache_src;
array<string> g_cache_dst;
bool g_failed = false;
uint g_fail_tick = 0;
string g_last_error = "";

string LoadSaved(const string &in key, const string &in fallback)
{
	string v = HostLoadString(key, "");
	if (v.empty())
		return fallback;
	return v;
}

void LoadConfig()
{
	g_model = LoadSaved(K_MODEL, DEFAULT_MODEL);
	g_endpoint = LoadSaved(K_ENDPOINT, DEFAULT_ENDPOINT);
	g_key = LoadSaved(K_KEY, "");
}

bool IsLocalEndpoint(const string &in url)
{
	string low = url;
	low.MakeLower();
	return low.find("http://127.0.0.1") == 0 || low.find("http://localhost") == 0 || low.find("http://[::1]") == 0;
}

string NormalizeEndpoint(const string &in raw)
{
	string url = raw;
	url.Trim();
	while (url.length() > 0 && url.substr(url.length() - 1, 1) == "/")
		url = url.substr(0, url.length() - 1);
	if (url.empty())
		return DEFAULT_ENDPOINT;
	if (url.find("chat/completions") == -1)
		url += "/chat/completions";
	return url;
}

// ---------------------------------------------------------------------------
// Text / JSON helpers
// ---------------------------------------------------------------------------

string JsonEscape(const string &in s)
{
	string escaped = "";
	for (uint i = 0; i < s.length(); i++)
	{
		uint8 c = s[i];
		if (c == 34)        escaped += "\\\"";
		else if (c == 92)   escaped += "\\\\";
		else if (c == 10)   escaped += "\\n";
		else if (c == 13)   escaped += "\\r";
		else if (c == 9)    escaped += "\\t";
		else if (c < 32)    escaped += " ";
		else                escaped += s.substr(i, 1);
	}
	return escaped;
}

string StripPrefix(const string &in s, const string &in prefix)
{
	if (s.length() >= prefix.length() && s.substr(0, prefix.length()) == prefix)
		return s.substr(prefix.length(), s.length() - prefix.length());
	return s;
}

string CleanOutput(const string &in raw)
{
	string s = raw;
	s.Trim();
	s.replace("\r", "");

	// Some local reasoning models put their scratch work in <think> tags.
	int thinkEnd = s.find("</think>");
	if (thinkEnd != -1)
		s = s.substr(thinkEnd + 8, s.length() - thinkEnd - 8);
	s.Trim();

	// Strip a markdown code fence if a model wraps the output in one.
	if (s.length() >= 6 && s.substr(0, 3) == "```")
	{
		int lineEnd = s.find("\n");
		if (lineEnd != -1)
			s = s.substr(lineEnd + 1, s.length() - lineEnd - 1);
		int fence = s.find("```");
		if (fence != -1)
			s = s.substr(0, fence);
		s.Trim();
	}

	// Models occasionally ignore "only output the translation".
	array<string> prefixes;
	prefixes.insertLast("译文：");
	prefixes.insertLast("翻译：");
	prefixes.insertLast("翻译结果：");
	prefixes.insertLast("中文翻译：");
	prefixes.insertLast("译文:");
	prefixes.insertLast("翻译:");
	prefixes.insertLast("Translation:");
	prefixes.insertLast("Chinese:");
	for (uint i = 0; i < prefixes.length(); i++)
	{
		string p = prefixes[i];
		if (p == "Translation:" || p == "Chinese:")
		{
			p = StripPrefix(s, p);
			p.Trim();
			if (p != s)
				s = p;
		}
		else
		{
			s = StripPrefix(s, prefixes[i]);
		}
	}
	s.Trim();
	return s;
}

string OneLine(const string &in raw)
{
	string s = raw;
	s.replace("\r", " ");
	s.replace("\n", " ");
	s.Trim();
	if (s.length() > 200)
		s = s.substr(0, 200);
	return s;
}

string ApiErrorText(const string &in body)
{
	JsonReader reader;
	JsonValue root;
	if (reader.parse(body, root) && root.isObject())
	{
		JsonValue e = root["error"];
		if (e.isObject())
		{
			JsonValue msg = e["message"];
			if (msg.isString())
				return OneLine(msg.asString());
		}
		if (e.isString())
			return OneLine(e.asString());
		JsonValue message = root["message"];
		if (message.isString())
			return OneLine(message.asString());
	}
	return "";
}

// ---------------------------------------------------------------------------
// HTTP
// ---------------------------------------------------------------------------

string AuthHeaders(const string &in key)
{
	string headers = "Content-Type: application/json\r\nAccept: application/json\r\n";
	if (!key.empty() && key != "nullkey")
		headers += "Authorization: Bearer " + key + "\r\n";
	return headers;
}

int PostJson(const string &in endpoint, const string &in key, const string &in body, string &out response)
{
	response = "";
	uintptr http = HostOpenHTTP(endpoint, USER_AGENT, AuthHeaders(key), body);
	if (http == 0)
		return 0;
	int status = HostGetStatusHTTP(http);
	response = HostGetContentHTTP(http);
	HostCloseHTTP(http);
	return status;
}

// Returns true if a Chat Completions response contains at least one choice.
bool HasChoice(const string &in body)
{
	JsonReader reader;
	JsonValue root;
	if (!reader.parse(body, root) || !root.isObject())
		return false;
	JsonValue choices = root["choices"];
	return choices.isArray() && choices.size() > 0;
}

string LoginFailureText(int status, const string &in body)
{
	string detail = ApiErrorText(body);
	if (detail.empty() && !body.empty())
	{
		string low = body;
		low.MakeLower();
		if (low.find("<html") != -1 || low.find("<!doctype") != -1)
			detail = "服务器返回了网页而不是 API 响应，请检查接口地址";
	}
	if (detail.empty())
		return "连接失败（HTTP " + formatInt(status) + "）。请检查 API Key、网络或接口地址。";
	return "连接失败（HTTP " + formatInt(status) + "）：" + detail;
}

// ---------------------------------------------------------------------------
// Login / account settings
// ---------------------------------------------------------------------------

string ServerLogin(string User, string Pass)
{
	User.Trim();
	Pass.Trim();

	string model = g_model;
	string endpoint = g_endpoint;
	string key = g_key;
	bool newCredentials = false;

	string userSpec = User;
	if (!userSpec.empty())
	{
		int sep = userSpec.find("|");
		string newModel = model;
		string newEndpoint = endpoint;
		if (sep != -1)
		{
			newModel = userSpec.substr(0, sep);
			newModel.Trim();
			newEndpoint = NormalizeEndpoint(userSpec.substr(sep + 1, userSpec.length() - sep - 1));
		}
		else if (userSpec.find("http://") == 0 || userSpec.find("https://") == 0)
		{
			newEndpoint = NormalizeEndpoint(userSpec);
		}
		else
		{
			newModel = userSpec;
		}
		if (newModel.empty())
			newModel = DEFAULT_MODEL;
		if (newModel != model || newEndpoint != endpoint)
			newCredentials = true;
		model = newModel;
		endpoint = newEndpoint;
	}

	if (!Pass.empty())
	{
		key = Pass;
		newCredentials = true;
	}

	if (key.empty())
	{
		if (IsLocalEndpoint(endpoint))
			key = "nullkey";
		else
			return "请填写 API Key。DeepSeek 密钥可在 platform.deepseek.com 创建。";
	}

	if (!newCredentials && !key.empty())
		return "200 ok";

	// A single very small request verifies URL, model access, and the key.
	// It also warms up the TLS connection used by the first subtitle.
	HostIncTimeOut(30000);
	string body = "{\"model\":\"" + JsonEscape(model)
		+ "\",\"messages\":[{\"role\":\"user\",\"content\":\"Reply with OK.\"}],"
		+ "\"max_tokens\":8,\"temperature\":0,\"stream\":false}";
	string response = "";
	int status = PostJson(endpoint, key, body, response);
	if (status == 0)
		return "连接失败：无法访问 " + endpoint + "。请检查网络和接口地址。";
	if (status != 200)
		return LoginFailureText(status, response);
	if (!HasChoice(response))
	{
		string detail = ApiErrorText(response);
		if (detail.empty())
			detail = OneLine(response);
		return "接口返回异常：" + detail;
	}

	g_model = model;
	g_endpoint = endpoint;
	g_key = key;
	HostSaveString(K_MODEL, g_model);
	HostSaveString(K_ENDPOINT, g_endpoint);
	HostSaveString(K_KEY, g_key);
	g_failed = false;
	g_last_error = "";
	HostPrintUTF8("[JpAi] Config saved; endpoint=" + g_endpoint + "; model=" + g_model + "\n");
	return "200 ok";
}

void ServerLogout()
{
	g_key = "";
	HostSaveString(K_KEY, "");
	g_hist_src.resize(0);
	g_hist_dst.resize(0);
	g_cache_src.resize(0);
	g_cache_dst.resize(0);
	HostPrintUTF8("[JpAi] API key cleared.\n");
}

array<string> GetSrcLangs()
{
	array<string> ret;
	ret.insertLast("ja");
	return ret;
}

array<string> GetDstLangs()
{
	array<string> ret;
	// "zh" is what older/other built-in Japanese plugins use for Simplified Chinese.
	// Accepting both also makes switching plugins keep the existing language choice.
	ret.insertLast("zh");
	ret.insertLast("zh-CN");
	return ret;
}

// ---------------------------------------------------------------------------
// Translation
// ---------------------------------------------------------------------------

string GetSystemPrompt()
{
	return "You are a professional subtitle translator. Translate Japanese dialogue into natural, concise Simplified Chinese for on-screen subtitles.\n"
		+ "Rules:\n"
		+ "1. Output ONLY the Chinese translation. No notes, explanations, romanization, quotation marks added by you, or labels.\n"
		+ "2. Preserve meaning, tone, register, emotion and humour. Do not add or omit information, and do not sanitize or weaken the original.\n"
		+ "3. Use idiomatic spoken Chinese, not literal word-for-word Japanese sentence structure.\n"
		+ "4. Keep names, honorifics, numbers and recurring terms consistent with the earlier context.\n"
		+ "5. Keep it short enough to read while watching. You may drop meaningless verbal fillers, but never drop facts.\n"
		+ "6. If the input is already Chinese, return it unchanged.\n"
		+ "7. Earlier user/assistant pairs are previous subtitles for context only. Translate only the final user message.";
}

string LookupCache(const string &in source)
{
	for (uint i = 0; i < g_cache_src.length(); i++)
	{
		if (g_cache_src[i] == source)
			return g_cache_dst[i];
	}
	return "";
}

void StoreCache(const string &in source, const string &in translated)
{
	if (g_cache_src.length() >= CACHE_LIMIT)
	{
		g_cache_src.removeAt(0);
		g_cache_dst.removeAt(0);
	}
	g_cache_src.insertLast(source);
	g_cache_dst.insertLast(translated);
}

void Remember(const string &in source, const string &in translated)
{
	if (g_hist_src.length() >= CONTEXT_PAIRS)
	{
		g_hist_src.removeAt(0);
		g_hist_dst.removeAt(0);
	}
	g_hist_src.insertLast(source);
	g_hist_dst.insertLast(translated);
}

string TranslationFailed(const string &in detail)
{
	g_failed = true;
	g_fail_tick = HostGetTickCount();
	g_last_error = detail;
	HostPrintUTF8("[JpAi] Translation failed: " + detail + "\n");
	if (detail.empty())
		return "〔翻译失败：请检查网络或 API 设置〕";
	return "〔翻译失败：" + detail + "〕";
}

string Translate(string Text, string &in SrcLang, string &in DstLang)
{
	string source = Text;
	source.Trim();
	if (source.empty())
		return "";

	// PotPlayer must treat every non-empty return value, including cache hits
	// and error messages, as UTF-8. Without this, a cached Chinese line is
	// rendered using the system ANSI code page and appears as mojibake.
	SrcLang = "UTF8";
	DstLang = "UTF8";

	string cached = LookupCache(source);
	if (!cached.empty())
		return cached;

	if (g_failed && (HostGetTickCount() - g_fail_tick) < FAIL_COOLDOWN_MS)
		return "〔翻译暂不可用，稍后自动重试〕";

	if (g_key.empty())
		return TranslationFailed("尚未配置 API Key");

	string messages = "[{\"role\":\"system\",\"content\":\"" + JsonEscape(GetSystemPrompt()) + "\"}";
	for (uint i = 0; i < g_hist_src.length(); i++)
	{
		messages += ",{\"role\":\"user\",\"content\":\"" + JsonEscape(g_hist_src[i]) + "\"}";
		messages += ",{\"role\":\"assistant\",\"content\":\"" + JsonEscape(g_hist_dst[i]) + "\"}";
	}
	messages += ",{\"role\":\"user\",\"content\":\"" + JsonEscape(source) + "\"}]";

	string body = "{\"model\":\"" + JsonEscape(g_model) + "\",\"temperature\":0.2,\"max_tokens\":400,\"stream\":false,\"messages\":" + messages + "}";
	string response = "";
	int status = PostJson(g_endpoint, g_key, body, response);
	if (status == 0)
	{
		// One quick retry for a dropped local connection.
		HostSleep(200);
		status = PostJson(g_endpoint, g_key, body, response);
	}
	if (status == 0)
		return TranslationFailed("网络连接失败");
	if (status != 200)
	{
		string detail = ApiErrorText(response);
		if (detail.empty())
			detail = "HTTP " + formatInt(status);
		return TranslationFailed(detail);
	}

	JsonReader reader;
	JsonValue root;
	if (!reader.parse(response, root) || !root.isObject())
		return TranslationFailed("API 返回的不是有效 JSON");

	JsonValue choices = root["choices"];
	if (!choices.isArray() || choices.size() <= 0)
	{
		string detail = ApiErrorText(response);
		if (detail.empty())
			detail = "响应中没有译文";
		return TranslationFailed(detail);
	}
	JsonValue message = choices[0]["message"];
	if (!message.isObject() || !message["content"].isString())
		return TranslationFailed("响应中没有译文内容");

	string translated = CleanOutput(message["content"].asString());
	if (translated.empty())
		return TranslationFailed("模型返回了空译文");

	g_failed = false;
	g_last_error = "";
	Remember(source, translated);
	StoreCache(source, translated);
	return translated;
}

// ---------------------------------------------------------------------------
// Lifecycle
// ---------------------------------------------------------------------------

void OnInitialize()
{
	LoadConfig();
	HostPrintUTF8("[JpAi] Translator loaded. model=" + g_model + "; endpoint=" + g_endpoint + "\n");
}

void OnFinalize()
{
	HostPrintUTF8("[JpAi] Translator unloaded.\n");
}
