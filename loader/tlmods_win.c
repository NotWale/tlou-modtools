/* SPDX-License-Identifier: MIT
 * tlmods.dll - tlmods.so for Windows: shows the game's archives with mods in them, without changing or copying them.
 *
 * play_windows.py loads it into the port's gow3-probe.exe before the game starts. It answers the C library calls that
 * program itself makes for the archives of the patch file (see tlmods.c for that file; there the "device" is the volume's
 * serial number and the "inode" the file index). Only the import table of the running program is redirected: no file of
 * the port changes, and calls for all other files go straight on.
 *
 *   x86_64-w64-mingw32-gcc -O2 -Wall -ffreestanding -fno-stack-protector -shared -nostdlib -s -Wl,-e,DllMain \
 *       -Wl,--no-insert-timestamp -o tlmods.dll tlmods_win.c -lkernel32
 */
#define WIN32_LEAN_AND_MEAN
#define _WIN32_WINNT 0x0A00
#include <windows.h>
#include <stdint.h>
#include <sys/stat.h>

typedef struct __attribute__((packed)) { uint64_t start, length, source; uint32_t from, zero; } Extent;   /* (at any address) */
typedef struct {
    uint64_t dev, ino, old_size, size;
    uint32_t count, name_length;
    const char *name;
    const Extent *extents;
    volatile LONG opened, used;
} Archive;

#define FDS 8192            /* the most the C library has */
#define OPEN 1024
#define NAMES 1024
static Archive *archives;
static uint32_t archive_count;
static HANDLE patch = INVALID_HANDLE_VALUE, log_file = INVALID_HANDLE_VALUE;
static Archive *volatile by_fd[FDS];
static struct { HANDLE volatile handle; Archive *archive; } by_handle[OPEN];
static volatile LONG handles_top;
static SRWLOCK handles_lock = SRWLOCK_INIT;

static int (*real_open)(const char *, int, ...);
static int (*real_close)(int);
static int (*real_read)(int, void *, unsigned);
static int64_t (*real_lseek)(int, int64_t, int);
static int (*real_fstat)(int, struct _stat64 *);
static int (*real_stat)(const char *, struct _stat64 *);
static BOOL (WINAPI *real_ReadFile)(HANDLE, LPVOID, DWORD, LPDWORD, LPOVERLAPPED);
static intptr_t (*get_osfhandle)(int);
static int *(*get_errno)(void);

/* ---- log: a line per event, also from several threads (the file is opened for appending) ---- */

static void note(const char *a, uint32_t length, const char *b) {
    char line[NAMES + 256];
    DWORD n = 0, wrote;
    if (log_file == INVALID_HANDLE_VALUE) return;
    for (uint32_t i = 0; i < length && n < NAMES; i++) line[n++] = a[i];
    while (*b && n < sizeof line - 1) line[n++] = *b++;
    line[n++] = '\n';
    WriteFile(log_file, line, n, &wrote, NULL);
}

/* ---- the patch file ---- */

static int get(const uint8_t **p, const uint8_t *end, void *out, size_t n) {
    if ((size_t)(end - *p) < n) return 0;
    for (size_t i = 0; i < n; i++) ((uint8_t *)out)[i] = (*p)[i];
    *p += n;
    return 1;
}

/* Memory from the top of the address space: the port needs fixed addresses further down for the game. */
static void *memory(size_t n) { return VirtualAlloc(NULL, n, MEM_RESERVE | MEM_COMMIT | MEM_TOP_DOWN, PAGE_READWRITE); }

/* The archives of the patch file, or 0 when it is not one that can be used as a whole. The table stays in memory. */
static int parse(const uint8_t *p, const uint8_t *end, uint64_t patch_size) {
    static const char magic[] = "TLPATCH1";
    char head[8];
    if (!get(&p, end, head, 8) || !get(&p, end, &archive_count, 4)) return 0;
    for (int i = 0; i < 8; i++) if (head[i] != magic[i]) return 0;
    if (archive_count > 1024 || !(archives = memory((archive_count + 1) * sizeof *archives))) return 0;
    for (uint32_t i = 0; i < archive_count; i++) {
        Archive *a = &archives[i];
        uint64_t at = 0;
        if (!get(&p, end, &a->dev, 32) || !get(&p, end, &a->count, 4) || !get(&p, end, &a->name_length, 4)) return 0;
        if (a->name_length > NAMES || (size_t)(end - p) < a->name_length) return 0;
        a->name = (const char *)p;
        p += a->name_length;
        if (!a->count || (size_t)(end - p) / sizeof(Extent) < a->count) return 0;
        a->extents = (const Extent *)p;
        p += a->count * sizeof(Extent);
        for (uint32_t e = 0; e < a->count; e++) {
            const Extent *x = &a->extents[e];
            uint64_t limit = x->from ? patch_size : a->old_size;
            if (x->start != at || !x->length || x->from > 1 || x->source > limit || x->length > limit - x->source) return 0;
            at += x->length;
        }
        if (at != a->size) return 0;
    }
    return 1;
}

static BOOL read_at(HANDLE h, void *buffer, DWORD n, uint64_t offset, DWORD *got) {
    OVERLAPPED at = {0};
    at.Offset = (DWORD)offset;
    at.OffsetHigh = (DWORD)(offset >> 32);
    *got = 0;
    return real_ReadFile(h, buffer, n, got, &at);
}

static int load_patch(const wchar_t *path) {
    LARGE_INTEGER size;
    uint64_t table_size = 0;
    uint8_t *table;
    DWORD got;
    patch = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (patch == INVALID_HANDLE_VALUE || !GetFileSizeEx(patch, &size) || size.QuadPart < 8) return 0;
    /* The first 8 bytes are the size of the table; the data follows it. */
    if (!read_at(patch, &table_size, 8, 0, &got) || got != 8) return 0;
    if (table_size > (uint64_t)size.QuadPart - 8 || !table_size || table_size >= 1u << 28 || !(table = memory(table_size))) return 0;
    return read_at(patch, table, (DWORD)table_size, 8, &got) && got == table_size &&
           parse(table, table + table_size, (uint64_t)size.QuadPart);
}

/* ---- which file is it ---- */

static Archive *archive_of(HANDLE h) {
    BY_HANDLE_FILE_INFORMATION f;
    if (h == INVALID_HANDLE_VALUE || GetFileType(h) != FILE_TYPE_DISK || !GetFileInformationByHandle(h, &f)) return NULL;
    uint64_t ino = (uint64_t)f.nFileIndexHigh << 32 | f.nFileIndexLow, size = (uint64_t)f.nFileSizeHigh << 32 | f.nFileSizeLow;
    for (uint32_t i = 0; i < archive_count; i++)
        if (archives[i].ino == ino && archives[i].dev == f.dwVolumeSerialNumber && archives[i].old_size == size)
            return &archives[i];
    return NULL;
}

static Archive *archive_fd(int fd) { return fd >= 0 && fd < FDS ? by_fd[fd] : NULL; }

static Archive *archive_handle(HANDLE h) {
    for (LONG i = 0, n = handles_top; i < n; i++)
        if (by_handle[i].handle == h) return by_handle[i].archive;
    return NULL;
}

static int remember(HANDLE h, Archive *a) {
    int done = 0;
    AcquireSRWLockExclusive(&handles_lock);
    for (LONG i = 0; i < OPEN && !done; i++)
        if (!by_handle[i].handle) {
            by_handle[i].archive = a;
            MemoryBarrier();
            by_handle[i].handle = h;
            if (i >= handles_top) handles_top = i + 1;
            done = 1;
        }
    ReleaseSRWLockExclusive(&handles_lock);
    return done;
}

static void forget(HANDLE h) {
    AcquireSRWLockExclusive(&handles_lock);
    for (LONG i = 0; i < handles_top; i++) if (by_handle[i].handle == h) by_handle[i].handle = NULL;
    ReleaseSRWLockExclusive(&handles_lock);
}

/* ---- reading ---- */

/* The bytes at `offset` of the modded archive. FALSE only when nothing could be read (GetLastError says why). */
static BOOL modded_read(Archive *a, HANDLE h, void *buffer, DWORD size, uint64_t offset, DWORD *done) {
    *done = 0;
    if (offset >= a->size || !size) return TRUE;
    if (size > a->size - offset) size = (DWORD)(a->size - offset);
    uint32_t lo = 0, hi = a->count - 1;                  /* the extent that has `offset` in it */
    while (lo < hi) {
        uint32_t mid = (lo + hi + 1) / 2;
        if (a->extents[mid].start <= offset) lo = mid; else hi = mid - 1;
    }
    while (*done < size) {
        const Extent *x = &a->extents[lo];
        uint64_t in = offset + *done - x->start;
        DWORD n = size - *done, got;
        if (n > x->length - in) n = (DWORD)(x->length - in);
        /* Windows writes into the game's memory itself, as it does without mods (a copy here could hit pages the port
         * watches). */
        if (!read_at(x->from ? patch : h, (char *)buffer + *done, n, x->source + in, &got)) return *done > 0;
        if (!got) break;
        if (x->from && !InterlockedExchange(&a->used, 1)) note(a->name, a->name_length, ": modded data read");
        *done += got;
        if (got == x->length - in) lo++;
    }
    return TRUE;
}

/* ---- the calls the port makes ---- */

static int hook_open(const char *path, int flags, int mode) {
    int fd = real_open(path, flags, mode);
    if (fd >= 0 && fd < FDS) {
        DWORD error = GetLastError();
        HANDLE h = (HANDLE)get_osfhandle(fd);
        Archive *a = archive_of(h);
        if (a && !remember(h, a)) {
            note(a->name, a->name_length, ": ERROR: too many open files, read without mods");
            a = NULL;
        }
        if (a && !InterlockedExchange(&a->opened, 1)) note(a->name, a->name_length, ": opened");
        by_fd[fd] = a;
        SetLastError(error);
    }
    return fd;
}

static int hook_close(int fd) {
    if (archive_fd(fd)) {
        by_fd[fd] = NULL;
        forget((HANDLE)get_osfhandle(fd));
    }
    return real_close(fd);
}

static int hook_read(int fd, void *buffer, unsigned size) {
    Archive *a = archive_fd(fd);
    DWORD got;
    if (!a) return real_read(fd, buffer, size);
    int64_t at = real_lseek(fd, 0, 1);
    if (at < 0) return -1;
    if (size > 0x7fffffff) size = 0x7fffffff;
    BOOL ok = modded_read(a, (HANDLE)get_osfhandle(fd), buffer, size, (uint64_t)at, &got);
    real_lseek(fd, at + got, 0);                         /* (reading at an offset moves the position too) */
    if (ok) return (int)got;
    *get_errno() = GetLastError() == ERROR_ACCESS_DENIED ? 9 : 22;      /* what the C library makes of it */
    return -1;
}

static int64_t hook_lseek(int fd, int64_t offset, int whence) {
    Archive *a = archive_fd(fd);
    return a && whence == 2 ? real_lseek(fd, (int64_t)a->size + offset, 0) : real_lseek(fd, offset, whence);
}

static int hook_fstat(int fd, struct _stat64 *st) {
    int result = real_fstat(fd, st);
    Archive *a = result ? NULL : archive_fd(fd);
    if (a) st->st_size = (int64_t)a->size;
    return result;
}

static int hook_stat(const char *path, struct _stat64 *st) {
    int result = real_stat(path, st);
    if (result) return result;
    for (uint32_t i = 0; i < archive_count; i++) {
        if (archives[i].old_size != (uint64_t)st->st_size) continue;
        HANDLE h = CreateFileA(path, 0, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL, OPEN_EXISTING,
                               FILE_FLAG_BACKUP_SEMANTICS, NULL);
        Archive *a = archive_of(h);
        if (h != INVALID_HANDLE_VALUE) CloseHandle(h);
        if (a) st->st_size = (int64_t)a->size;
        break;
    }
    return result;
}

static BOOL WINAPI hook_ReadFile(HANDLE h, LPVOID buffer, DWORD size, LPDWORD read, LPOVERLAPPED at) {
    Archive *a = archive_handle(h);
    LARGE_INTEGER zero = {0}, to;
    DWORD got;
    if (!a) return real_ReadFile(h, buffer, size, read, at);
    if (at) to.QuadPart = (int64_t)((uint64_t)at->OffsetHigh << 32 | at->Offset);
    else if (!SetFilePointerEx(h, zero, &to, FILE_CURRENT)) return FALSE;
    BOOL ok = modded_read(a, h, buffer, size, (uint64_t)to.QuadPart, &got);
    DWORD error = GetLastError();
    if (read) *read = got;
    if (ok && at && size && !got) { ok = FALSE; error = ERROR_HANDLE_EOF; }      /* as ReadFile says it with an offset */
    to.QuadPart += got;
    SetFilePointerEx(h, to, NULL, FILE_BEGIN);
    if (!ok) SetLastError(error);
    return ok;
}

/* ---- redirecting them ---- */

static struct { const char *name; void *hook, **real; } hooks[] = {
    {"_open", hook_open, (void **)&real_open},         {"_close", hook_close, (void **)&real_close},
    {"_read", hook_read, (void **)&real_read},         {"_lseeki64", hook_lseek, (void **)&real_lseek},
    {"_fstat64", hook_fstat, (void **)&real_fstat},    {"_stat64", hook_stat, (void **)&real_stat},
    {"ReadFile", hook_ReadFile, (void **)&real_ReadFile},
};
#define HOOKS (sizeof hooks / sizeof *hooks)

static int same(const char *a, const char *b) {
    while (*a && *a == *b) a++, b++;
    return *a == *b;
}

/* The places in the program's import table that hold the addresses of these functions. */
static int find_imports(void ***slots) {
    uint8_t *base = (uint8_t *)GetModuleHandleW(NULL);
    IMAGE_NT_HEADERS64 *nt = (IMAGE_NT_HEADERS64 *)(base + ((IMAGE_DOS_HEADER *)base)->e_lfanew);
    IMAGE_DATA_DIRECTORY *dir = &nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT];
    size_t found = 0;
    if (!dir->VirtualAddress) return 0;
    for (IMAGE_IMPORT_DESCRIPTOR *d = (void *)(base + dir->VirtualAddress); d->Name; d++) {
        if (!d->OriginalFirstThunk) continue;
        IMAGE_THUNK_DATA64 *names = (void *)(base + d->OriginalFirstThunk), *at = (void *)(base + d->FirstThunk);
        for (; names->u1.AddressOfData; names++, at++) {
            if (names->u1.Ordinal & IMAGE_ORDINAL_FLAG64) continue;
            const char *name = ((IMAGE_IMPORT_BY_NAME *)(base + names->u1.AddressOfData))->Name;
            for (size_t i = 0; i < HOOKS; i++)
                if (!slots[i] && same(name, hooks[i].name)) { slots[i] = (void **)&at->u1.Function; found++; }
        }
    }
    return found == HOOKS;
}

static const char *start(void) {
    static wchar_t path[32768];
    void **slots[HOOKS] = {0};
    HMODULE c = NULL;
    DWORD n = GetEnvironmentVariableW(L"TLMT_LOG", path, 32768), old;
    if (n && n < 32768)
        log_file = CreateFileW(path, FILE_APPEND_DATA, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    n = GetEnvironmentVariableW(L"TLMT_PATCH", path, 32768);
    if (!n || n >= 32768) return NULL;
    if (!find_imports(slots)) return "ERROR: this version of the port reads its files in another way, the game runs without mods";
    for (size_t i = 0; i < HOOKS; i++) *hooks[i].real = *slots[i];
    if (!GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT, (LPCWSTR)*slots[0], &c) ||
        !(get_osfhandle = (void *)GetProcAddress(c, "_get_osfhandle")) || !(get_errno = (void *)GetProcAddress(c, "_errno")))
        return "ERROR: the C library was not found, the game runs without mods";
    if (!load_patch(path)) {
        archive_count = 0;
        return "ERROR: the prepared mods cannot be read, the game runs without mods";
    }
    for (size_t i = 0; i < HOOKS; i++) {
        if (!VirtualProtect(slots[i], 8, PAGE_READWRITE, &old)) {
            while (i--) if (VirtualProtect(slots[i], 8, PAGE_READWRITE, &old)) *slots[i] = *hooks[i].real;
            return "ERROR: Windows did not allow the loader to start, the game runs without mods";
        }
        *slots[i] = hooks[i].hook;
        VirtualProtect(slots[i], 8, old, &old);
    }
    return "loader ready";
}

BOOL WINAPI DllMain(HINSTANCE self, DWORD reason, LPVOID reserved) {
    (void)self, (void)reserved;
    if (reason == DLL_PROCESS_ATTACH) {
        const char *result = start();
        if (result) note("", 0, result);
    }
    return TRUE;
}
