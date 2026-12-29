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

// The addresses in this file are those of the preferred load address. Windows can load the program at another one.
static const ULONG_PTR kBase = 0x140000000;

static BYTE *At(ULONG_PTR address)
{
	static BYTE *const base = (BYTE *)GetModuleHandleW(NULL);
	return base + (address - kBase);
}

static bool Write(ULONG_PTR address, const void *bytes, size_t size)
{
	DWORD old;
	if (!VirtualProtect(At(address), size, PAGE_EXECUTE_READWRITE, &old))
		return false;
	memcpy(At(address), bytes, size);
	VirtualProtect(At(address), size, old, &old);
	return FlushInstructionCache(GetCurrentProcess(), At(address), size) != 0;
}

// A material without its shaders compiles again and loses the look of the game. Imported packages keep the shaders in
// "SeekFreeShaderCache" objects, and the editor loads those only with the whole package.
namespace shaders
{
	typedef void (*PostLoad)(BYTE *object);
	typedef BOOL (*Permutation)(BYTE *material, int *switches, BYTE *resource, int platform, int quality, BOOL flush, BOOL dump);

	static bool IsCache(int name)
	{
		const BYTE *entry = (*(BYTE ***)At(0x1453545C0))[name];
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
			if (BYTE *cache = ((CreateExport)At(0x1401601B0))(linker, i)) {
				BYTE *archive = linker + 0x1C8;
				(*(Preload **)archive)[4](archive, cache);
			}
		}
	}

	template <ULONG_PTR Original> static void LoadFirst(BYTE *object)
	{
		Load(object);
		((PostLoad)At(Original))(object);
	}

	// Gives a material instance the shaders of its switches. The editor makes the texture list again from the graph of the
	// parent each time, but a material from a game has no graph. The stored list is right while the parent has the same Id.
	static BOOL Find(BYTE *material, int *switches, BYTE *resource, int platform, int quality, BOOL flush, BOOL dump)
	{
		const BYTE *parent = *(BYTE **)(material + 0x77C + quality * 8);
		if (flush || !parent || !*(int *)(resource + 0x10) || memcmp(switches, parent + 0x8C, 16))
			return ((Permutation)At(0x1403E6DF0))(material, switches, resource, platform, quality, flush, dump);
		// The switches stay on the parent during the search, because missing shaders compile here.
		((void (*)(BYTE *, int *))At(0x1403DDEA0))(material, switches);
		BOOL found = ((BOOL (*)(BYTE *, int *, int, int))At(0x140450140))(resource, switches, platform, quality);
		((void (*)(BYTE *))At(0x1403DE070))(material);
		return found;
	}

	static bool ReadsTextures(const BYTE *shaders)
	{
		// The numbers of 2D textures in the four kinds of shaders, and of cube textures.
		for (int at : { 0x128, 0x138, 0x168, 0x198, 0x1C8 })
			if (*(const int *)(shaders + at))
				return true;
		return false;
	}

	// Finds the shaders of a material. With stored shaders the editor also takes the stored texture list, and with an empty list
	// the material is white. Without the mark for a valid list, the editor makes the list again from the graph.
	static BOOL Prepare(BYTE *resource, int platform, int quality)
	{
		int switches[20] = {};
		memcpy(switches, resource + 0x8C, 16);
		((void *(*)(int))At(0x140556F30))(platform);	// loads the stored shaders
		const BYTE *stored = ((const BYTE *(*)(int *, int))At(0x140E3A9D0))(switches, platform);
		const BYTE *material = *(BYTE **)(resource + 0xD0);
		bool graph = material && *(int *)(material + 0x7BC);
		if (stored && graph && !*(int *)(resource + 0x10) && ReadsTextures(stored))
			*(DWORD *)(resource + 0xBC) &= ~0x20;
		return ((BOOL (*)(BYTE *, int, int))At(0x140453280))(resource, platform, quality);
	}

	static const ULONG_PTR kPrepareCall = 0x140418BF1;
	static const ULONG_PTR kPrepareAt = 0x143620F00;	// unused end of a code section

	static void InstallPrepare()
	{
		static const BYTE was[] = { 0xE8, 0x8A, 0xA6, 0x03, 0x00 }, empty[12] = {};	// call 140453280
		if (memcmp(At(kPrepareCall), was, sizeof(was)) || memcmp(At(kPrepareAt), empty, sizeof(empty)))
			return;
		BYTE far_jump[12] = { 0x48, 0xB8, 0, 0, 0, 0, 0, 0, 0, 0, 0xFF, 0xE0 };	// mov rax, Prepare; jmp rax
		BOOL (*prepare)(BYTE *, int, int) = Prepare;
		memcpy(far_jump + 2, &prepare, sizeof(prepare));
		int distance = (int)(kPrepareAt - kPrepareCall - 5);
		if (Write(kPrepareAt, far_jump, sizeof(far_jump)))
			Write(kPrepareCall + 1, &distance, sizeof(distance));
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
			if (((BYTE **)At(c.table))[c.entry] != At(c.original))
				return;
		for (const auto &c : kChanges)
			Write(c.table + 8 * c.entry, &c.with, sizeof(c.with));
	}
}

static bool FirstArgumentIs(const wchar_t *text)
{
	int count = 0;
	bool same = false;
	if (LPWSTR *args = CommandLineToArgvW(GetCommandLineW(), &count)) {
		same = count > 1 && _wcsicmp(args[1], text) == 0;
		LocalFree(args);
	}
	return same;
}

// The released program opens its window for every command line. A bake needs the cooker inside the same program.
namespace cooker
{
	typedef int (*Entry)(HINSTANCE, HINSTANCE, char *, int);
	struct String { wchar_t *text; int length, size; };

	static const ULONG_PTR kEntry = 0x143624EB8;	// import of wxEntry
	static const ULONG_PTR kFree = 0x143620600;		// unused end of a code section

	// Runs the cooker in the place of the window. Returns the exit code.
	static int Cook(HINSTANCE, HINSTANCE, char *, int)
	{
		std::wstring line = ((const wchar_t *(*)())At(0x1401674E0))();
		if (((int (*)(void *))At(0x1423093F0))(At(0x14542ADD0)))	// FEngineLoop::Init
			return 11;
		BYTE *type = ((BYTE *(*)())At(0x141D64F30))();	// UCookPackagesCommandlet
		if (!type)
			return 12;
		BYTE *cooker = ((BYTE *(*)(BYTE *, INT_PTR, ULONG64, ULONG64, void *, void *, void *, void *))At(0x142301C90))(
			type, -1, 0, 0, NULL, NULL, NULL, NULL);
		if (!cooker)
			return 13;
		void **table = *(void ***)cooker;
		((void (*)(BYTE *))table[80])(cooker);
		String text = { &line[0], (int)line.size() + 1, (int)line.size() + 1 };
		return ((int (*)(BYTE *, String *))table[79])(cooker, &text);
	}

	// Without a graphics device, these objects of the editor are empty and a check stops the program. The changes leave the
	// function at such a check.
	static const struct { ULONG_PTR at; BYTE size, was[8], now[8]; } kGuards[] = {
		{ 0x140F66188, 1, { 0x75 }, { 0xEB } },																// vertex declaration
		{ 0x1421E736C, 6, { 0xFF, 0x15, 0x16, 0xA3, 0x43, 0x01 }, { 0xE9, 0xA1, 0x00, 0x00, 0x00, 0x90 } },	// the same in Direct3D 9
		{ 0x1412869D3, 8, { 0xFF, 0x15, 0xAF, 0xAC, 0x39, 0x02, 0x85, 0xC0 },
			{ 0x31, 0xC0, 0xE9, 0x1B, 0x0B, 0x00, 0x00, 0x90 } },											// vertices of a terrain
		{ 0x141283274, 6, { 0xFF, 0x15, 0x0E, 0xE4, 0x39, 0x02 }, { 0xE9, 0xB6, 0x0C, 0x00, 0x00, 0x90 } },	// triangles of a terrain
		{ 0x141289454, 6, { 0xFF, 0x15, 0x2E, 0x82, 0x39, 0x02 }, { 0xE9, 0x83, 0x0C, 0x00, 0x00, 0x90 } },
	};

	// Gives back no shader state for an empty vertex declaration.
	static const BYTE kState[] = {
		0x48, 0x83, 0x7D, 0x88, 0x00,				// cmp qword ptr [rbp-78h], 0
		0x75, 0x18,									// jne full
		0x48, 0x8B, 0x45, 0x90,						// mov rax, [rbp-70h]
		0x48, 0x85, 0xC0,							// test rax, rax
		0x74, 0x07,									// je leave
		0x48, 0xC7, 0x00, 0x00, 0x00, 0x00, 0x00,	// mov qword ptr [rax], 0
		0x45, 0x31, 0xFF,							// leave: xor r15d, r15d
		0xE9, 0, 0, 0, 0,							// jmp 14102C200
		0x44, 0x8B, 0x5D, 0xC0,						// full: mov r11d, [rbp-40h]
		0x85, 0xDB,									// test ebx, ebx
		0xE9, 0, 0, 0, 0							// jmp 14102BF37
	};
	static const ULONG_PTR kStateAt = 0x14102BF31;
	static const BYTE kStateWas[] = { 0x44, 0x8B, 0x5D, 0xC0, 0x85, 0xDB };

	static void Jump(BYTE *code, ULONG_PTR from, ULONG_PTR to)
	{
		*code = 0xE9;
		*(int *)(code + 1) = (int)(to - from - 5);
	}

	static void Install()
	{
		for (const auto &g : kGuards)
			if (!memcmp(At(g.at), g.was, g.size))
				Write(g.at, g.now, g.size);

		static const BYTE empty[sizeof(kState)] = {};
		if (!memcmp(At(kStateAt), kStateWas, sizeof(kStateWas)) && !memcmp(At(kFree), empty, sizeof(empty))) {
			BYTE code[sizeof(kState)], jump[] = { 0, 0, 0, 0, 0, 0x90 };
			memcpy(code, kState, sizeof(code));
			Jump(code + 26, kFree + 26, 0x14102C200);
			Jump(code + 37, kFree + 37, 0x14102BF37);
			Jump(jump, kStateAt, kFree);
			if (Write(kFree, code, sizeof(code)))
				Write(kStateAt, jump, sizeof(jump));
		}

		HMODULE wx = GetModuleHandleW(L"wxmsw28u_core_vc_custom_64.dll");
		void *entry = wx ? (void *)GetProcAddress(wx, "?wxEntry@@YAHPEAUHINSTANCE__@@0PEADH@Z") : NULL;
		if (entry && *(void **)At(kEntry) == entry && FirstArgumentIs(L"CookPackages")) {
			Entry cook = Cook;
			Write(kEntry, &cook, sizeof(cook));
		}
	}
}

// Faults of the editor itself.
namespace faults
{
	// Closing a viewport deletes its input object but keeps the pointer. The exit closes each viewport again, deletes the
	// object a second time and crashes in the memory allocator. The change clears the pointer.
	static const BYTE kCloseWas[] = {
		0x48, 0x8B, 0x8B, 0xBC, 0x00, 0x00, 0x00,	// mov rcx, [rbx+0BCh]
		0xFF, 0x15, 0xCB, 0x9B, 0x3D, 0x01,			// call DestroyWindow
		0x48, 0x8B, 0x8B, 0xCC, 0x00, 0x00, 0x00,	// mov rcx, [rbx+0CCh]
		0xE8, 0x87, 0xAD, 0xE4, 0xFD				// call appFree
	};
	static const BYTE kCloseNow[] = {
		0x48, 0x8B, 0xCF,							// mov rcx, rdi (the window)
		0xFF, 0x15, 0xCF, 0x9B, 0x3D, 0x01,			// call DestroyWindow
		0x48, 0x87, 0xAB, 0xCC, 0x00, 0x00, 0x00,	// xchg rbp, [rbx+0CCh] (rbp is 0)
		0x48, 0x8B, 0xCD,							// mov rcx, rbp
		0xE8, 0x88, 0xAD, 0xE4, 0xFD,				// call appFree
		0x90
	};

	// The id of the hidden switch of a landscape material comes from memory without a value. After each load the material
	// looks changed, and the editor asks for a new save of the map. The change gives the switch the id 0.
	static const BYTE kSwitchWas[] = {
		0x8B, 0x45, 0xB7, 0x89, 0x01,				// mov eax, [rbp-49h]; mov [rcx], eax
		0x8B, 0x45, 0xBB, 0x89, 0x41, 0x04,			// the same for the other three parts of the id
		0x8B, 0x45, 0xBF, 0x89, 0x41, 0x08,
		0x8B, 0x45, 0xC3, 0x89, 0x41, 0x0C
	};
	static const BYTE kSwitchNow[] = {
		0x4C, 0x89, 0x31,							// mov [rcx], r14 (r14 is 0)
		0x4C, 0x89, 0x71, 0x08,						// mov [rcx+8], r14
		0xEB, 0x0E,									// jmp over the rest
		0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90, 0x90
	};

	template <size_t Size> static void Change(ULONG_PTR at, const BYTE (&was)[Size], const BYTE (&now)[Size])
	{
		if (!memcmp(At(at), was, Size))
			Write(at, now, Size);
	}

	static void Install()
	{
		Change(0x142248BA0, kCloseWas, kCloseNow);
		Change(0x140442380, kSwitchWas, kSwitchNow);
	}
}

// The addresses are right only for the released build.
static bool IsKnownBuild()
{
	BYTE *base = At(kBase);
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
	// The program opens the editor window for every command line, except for the cooker.
	return !FirstArgumentIs(L"CookPackages");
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
		if (IsKnownBuild()) {
			shaders::Install();
			shaders::InstallPrepare();
			cooker::Install();
			faults::Install();
		}
		if (IsEditor()) {
			if (HANDLE thread = CreateThread(NULL, 0, WaitForFrame, NULL, 0, NULL))
				CloseHandle(thread);
		}
	}
	return TRUE;
}
