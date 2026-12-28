// Loads the BLR SDK into the community editor. The editor imports DINPUT8.dll, and Windows takes the copy next to the
// program first. Every DirectInput call goes on to the DLL of Windows.
#include <windows.h>
#include <metahost.h>
#include <shellapi.h>
#include <string>

#pragma comment(lib, "mscoree.lib")
#pragma comment(lib, "user32.lib")
#pragma comment(lib, "shell32.lib")

static const wchar_t kEditor[] = L"FoxGame-x64-Release.exe";
static HMODULE g_self;
static HHOOK g_hook;
static UINT g_start;
static HWND g_frame;
static HANDLE g_taken;

// A material without its shaders compiles again and loses the look of the game. Imported packages keep the shaders in
// "SeekFreeShaderCache" objects, and the editor loads those only with the whole package.
namespace shaders
{
	typedef void (*PostLoad)(BYTE *object);
	typedef BOOL (*Permutation)(BYTE *material, int *switches, BYTE *resource, int platform, int quality, BOOL flush, BOOL dump);

	static bool IsCache(int name)
	{
		const BYTE *entry = (*(BYTE ***)0x1453545C0)[name];
		return entry && !(entry[8] & 1) && !strncmp((const char *)entry + 0x14, "SeekFreeShaderCache", 19);
	}

	// Loads the shader caches of the package that `object` comes from.
	static void Load(BYTE *object)
	{
		typedef BYTE *(*CreateExport)(BYTE *linker, int index);
		typedef void (*Preload)(BYTE *archive, BYTE *object);
		BYTE *linker = *(BYTE **)(object + 0x28);
		if (!linker)
			return;
		for (int i = 0; i < *(int *)(linker + 0x148); i++) {
			BYTE *entry = *(BYTE **)(linker + 0x140) + i * 0x64;
			if (*(BYTE **)(entry + 0x30) || !IsCache(*(int *)entry))
				continue;
			if (BYTE *cache = ((CreateExport)0x1401601B0)(linker, i)) {
				BYTE *archive = linker + 0x1C8;
				(*(Preload **)archive)[4](archive, cache);
			}
		}
	}

	template <ULONG_PTR Original> static void LoadFirst(BYTE *object)
	{
		Load(object);
		((PostLoad)Original)(object);
	}

	// Gives a material instance the shaders of its switches. The editor makes the texture list again from the graph of the
	// parent each time, but a material from a game has no graph. The stored list is right while the parent has the same Id.
	static BOOL Find(BYTE *material, int *switches, BYTE *resource, int platform, int quality, BOOL flush, BOOL dump)
	{
		const BYTE *parent = *(BYTE **)(material + 0x77C + quality * 8);
		if (flush || !parent || !*(int *)(resource + 0x10) || memcmp(switches, parent + 0x8C, 16))
			return ((Permutation)0x1403E6DF0)(material, switches, resource, platform, quality, flush, dump);
		// The switches stay on the parent during the search, because missing shaders compile here.
		((void (*)(BYTE *, int *))0x1403DDEA0)(material, switches);
		BOOL found = ((BOOL (*)(BYTE *, int *, int, int))0x140450140)(resource, switches, platform, quality);
		((void (*)(BYTE *))0x1403DE070)(material);
		return found;
	}

	static const struct { ULONG_PTR table; int entry; ULONG_PTR original; void *with; } kChanges[] = {
		// PostLoad of the material classes and of the two instance classes.
		{ 0x1438ECAA0, 8, 0x140418E60, LoadFirst<0x140418E60> },
		{ 0x1438ECF10, 8, 0x1402A7430, LoadFirst<0x1402A7430> },
		{ 0x1442EB380, 8, 0x140418E60, LoadFirst<0x140418E60> },
		{ 0x143963840, 8, 0x14045ED80, LoadFirst<0x14045ED80> },
		{ 0x1439657C0, 8, 0x14045EFB0, LoadFirst<0x14045EFB0> },
		// CompileStaticPermutation of the material classes.
		{ 0x1438ECAA0, 108, 0x1403E6DF0, Find },
		{ 0x1438ECF10, 108, 0x1403E6DF0, Find },
		{ 0x1442EB380, 108, 0x1403E6DF0, Find },
	};

	static void Install()
	{
		for (const auto &c : kChanges)
			if (((ULONG_PTR *)c.table)[c.entry] != c.original)
				return;
		for (const auto &c : kChanges) {
			void **entry = (void **)c.table + c.entry;
			DWORD old;
			if (VirtualProtect(entry, sizeof(*entry), PAGE_READWRITE, &old)) {
				*entry = c.with;
				VirtualProtect(entry, sizeof(*entry), old, &old);
			}
		}
	}
}

// The addresses are right only for the released build.
static bool IsKnownBuild()
{
	BYTE *base = (BYTE *)GetModuleHandleW(NULL);
	if (base != (BYTE *)0x140000000)
		return false;
	return ((IMAGE_NT_HEADERS *)(base + ((IMAGE_DOS_HEADER *)base)->e_lfanew))->FileHeader.TimeDateStamp == 0x5728DBD1;
}

static std::wstring FolderOf(HMODULE module)
{
	wchar_t path[MAX_PATH * 4] = L"";
	GetModuleFileNameW(module, path, ARRAYSIZE(path));
	std::wstring s(path);
	return s.substr(0, s.find_last_of(L'\\'));
}

static bool IsEditor()
{
	wchar_t path[MAX_PATH * 4] = L"";
	GetModuleFileNameW(NULL, path, ARRAYSIZE(path));
	const wchar_t *name = wcsrchr(path, L'\\');
	if (!name || _wcsicmp(name + 1, kEditor) != 0)
		return false;
	int count = 0;
	bool editor = false;
	if (LPWSTR *args = CommandLineToArgvW(GetCommandLineW(), &count)) {
		// The same program runs the cooker and the other commandlets. Those have no window.
		editor = count > 1 && _wcsicmp(args[1], L"editor") == 0;
		LocalFree(args);
	}
	return editor;
}

static void Report(const wchar_t *what, HRESULT hr)
{
	wchar_t text[300];
	swprintf_s(text, L"%s failed (0x%08lX). The editor works, but the BLR SDK menu is missing.", what, hr);
	MessageBoxW(g_frame, text, L"BLR SDK", MB_OK | MB_ICONWARNING);
}

static void StartManaged()
{
	std::wstring dll = FolderOf(g_self) + L"\\..\\..\\SDK\\bin\\BlrSdk.dll";
	wchar_t full[MAX_PATH * 4] = L"";
	GetFullPathNameW(dll.c_str(), ARRAYSIZE(full), full, NULL);
	if (GetFileAttributesW(full) == INVALID_FILE_ATTRIBUTES)
		return Report(L"Finding SDK\\bin\\BlrSdk.dll", HRESULT_FROM_WIN32(GetLastError()));
	ICLRMetaHost *meta = NULL;
	ICLRRuntimeInfo *info = NULL;
	ICLRRuntimeHost *host = NULL;
	HRESULT hr = CLRCreateInstance(CLSID_CLRMetaHost, IID_PPV_ARGS(&meta));
	if (SUCCEEDED(hr))
		hr = meta->GetRuntime(L"v4.0.30319", IID_PPV_ARGS(&info));
	if (SUCCEEDED(hr))
		hr = info->GetInterface(CLSID_CLRRuntimeHost, IID_PPV_ARGS(&host));
	if (SUCCEEDED(hr)) {
		DWORD result = 0;
		wchar_t frame[32];
		swprintf_s(frame, L"%lld", (long long)(LONG_PTR)g_frame);
		hr = host->ExecuteInDefaultAppDomain(full, L"BlrSdk.EditorEntry", L"Start", frame, &result);
	}
	if (host) host->Release();
	if (info) info->Release();
	if (meta) meta->Release();
	if (FAILED(hr))
		Report(L"Starting the SDK", hr);
}

// Runs on the user interface thread of the editor, when its message loop takes the start message.
static LRESULT CALLBACK OnMessage(int code, WPARAM wp, LPARAM lp)
{
	MSG *msg = (MSG *)lp;
	HHOOK hook = g_hook;
	if (code == HC_ACTION && wp == PM_REMOVE && msg->message == g_start && msg->hwnd == g_frame && hook) {
		g_hook = NULL;
		UnhookWindowsHookEx(hook);
		SetEvent(g_taken);
		StartManaged();
	}
	return CallNextHookEx(hook, code, wp, lp);
}

static bool IsFrame(HWND window)
{
	DWORD pid = 0;
	wchar_t title[256] = L"";
	GetWindowThreadProcessId(window, &pid);
	return pid == GetCurrentProcessId() && IsWindowVisible(window) && GetMenu(window)
		&& GetWindowTextW(window, title, ARRAYSIZE(title)) && wcsstr(title, L"Unreal Editor");
}

static BOOL CALLBACK FindFrame(HWND window, LPARAM)
{
	if (IsFrame(window))
		g_frame = window;
	return !g_frame;
}

static void CALLBACK OnShow(HWINEVENTHOOK, DWORD, HWND window, LONG object, LONG, DWORD, DWORD)
{
	if (object == OBJID_WINDOW && !g_frame && window && IsFrame(window)) {
		g_frame = window;
		PostQuitMessage(0);
	}
}

static DWORD WINAPI WaitForFrame(void *)
{
	// The title and the show event of the frame can come in any order.
	HWINEVENTHOOK shown = SetWinEventHook(EVENT_OBJECT_SHOW, EVENT_OBJECT_SHOW, NULL, OnShow, GetCurrentProcessId(), 0,
		WINEVENT_OUTOFCONTEXT);
	HWINEVENTHOOK named = SetWinEventHook(EVENT_OBJECT_NAMECHANGE, EVENT_OBJECT_NAMECHANGE, NULL, OnShow,
		GetCurrentProcessId(), 0, WINEVENT_OUTOFCONTEXT);
	EnumWindows(FindFrame, 0);
	MSG msg;
	while (!g_frame && GetMessageW(&msg, NULL, 0, 0) > 0)
		DispatchMessageW(&msg);
	UnhookWinEvent(shown);
	UnhookWinEvent(named);
	if (!g_frame)
		return 0;
	g_start = RegisterWindowMessageW(L"BlrSdk.Start");
	g_taken = CreateEventW(NULL, TRUE, FALSE, NULL);
	g_hook = SetWindowsHookExW(WH_GETMESSAGE, OnMessage, g_self, GetWindowThreadProcessId(g_frame, NULL));
	if (!g_hook || !PostMessageW(g_frame, g_start, 0, 0))
		Report(L"Reaching the editor window", HRESULT_FROM_WIN32(GetLastError()));
	else
		// Windows removes the hook when this thread ends.
		WaitForSingleObject(g_taken, INFINITE);
	return 0;
}

extern "C" HRESULT WINAPI Proxy_DirectInput8Create(HINSTANCE inst, DWORD version, REFIID iid, void **out, IUnknown *outer)
{
	typedef HRESULT(WINAPI * Create)(HINSTANCE, DWORD, REFIID, void **, IUnknown *);
	static Create create = NULL;
	if (!create) {
		// A name without a folder gives back this DLL, because its name is already loaded.
		wchar_t path[MAX_PATH] = L"";
		GetSystemDirectoryW(path, ARRAYSIZE(path));
		HMODULE dll = LoadLibraryW((std::wstring(path) + L"\\dinput8.dll").c_str());
		if (!dll)
			return HRESULT_FROM_WIN32(GetLastError());
		create = (Create)GetProcAddress(dll, "DirectInput8Create");
	}
	return create ? create(inst, version, iid, out, outer) : E_FAIL;
}

BOOL WINAPI DllMain(HINSTANCE self, DWORD reason, void *)
{
	if (reason == DLL_PROCESS_ATTACH) {
		g_self = self;
		DisableThreadLibraryCalls(self);
		if (IsKnownBuild())
			shaders::Install();
		if (IsEditor()) {
			if (HANDLE thread = CreateThread(NULL, 0, WaitForFrame, NULL, 0, NULL))
				CloseHandle(thread);
		}
	}
	return TRUE;
}
