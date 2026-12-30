/* SPDX-License-Identifier: MIT
 * tlmods.so - shows the game's archives with mods in them, without changing or copying them.
 *
 * Loaded into the port with LD_PRELOAD. TLMT_PATCH names a file made by tlmt.py: per archive a list of extents, which
 * say for every byte of the modded archive where it comes from: the original archive or the patch file. The port's reads
 * of these archives are answered from that list. All other files are not touched.
 *
 * Patch file, little-endian: "TLPATCH1", u32 archives; per archive u64 device, u64 inode, u64 original size, u64 modded
 * size, u32 extents, u32 name length, name; per extent u64 start, u64 length, u64 source offset, u32 source (0 archive,
 * 1 patch file), u32 0. Extents are sorted and cover the whole modded archive.
 *
 *   gcc -O2 -shared -fPIC -Wall -o tlmods.so tlmods.c -ldl
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

typedef struct { uint64_t start, length, source; uint32_t from, zero; } Extent;
typedef struct {
    uint64_t dev, ino, old_size, size;
    uint32_t count;
    char *name;
    Extent *extents;
    atomic_int opened, used;
} Archive;

#define FDS 65536
static Archive *archives;
static uint32_t archive_count;
static int patch_fd = -1, log_fd = -1;
static _Atomic(Archive *) by_fd[FDS];

static int (*real_open)(const char *, int, ...);
static int (*real_close)(int);
static ssize_t (*real_pread)(int, void *, size_t, off_t);
static ssize_t (*real_read)(int, void *, size_t);
static off_t (*real_lseek)(int, off_t, int);
static int (*real_fstat)(int, struct stat *);
static int (*real_stat)(const char *, struct stat *);

static void find_real(void) {
    if (real_stat) return;
    real_open = dlsym(RTLD_NEXT, "open");
    real_close = dlsym(RTLD_NEXT, "close");
    real_pread = dlsym(RTLD_NEXT, "pread");
    real_read = dlsym(RTLD_NEXT, "read");
    real_lseek = dlsym(RTLD_NEXT, "lseek");
    real_fstat = dlsym(RTLD_NEXT, "fstat");
    real_stat = dlsym(RTLD_NEXT, "stat");
}

static void note(const char *format, ...) {
    char line[1024];
    va_list args;
    if (log_fd < 0) return;
    va_start(args, format);
    int n = vsnprintf(line, sizeof line, format, args);
    va_end(args);
    if (n > (int)sizeof line - 1) n = sizeof line - 1;
    if (n > 0 && write(log_fd, line, (size_t)n) < 0) { /* a log that cannot be written is no reason to stop */ }
}

static int get(const uint8_t **p, const uint8_t *end, void *out, size_t n) {
    if ((size_t)(end - *p) < n) return 0;
    memcpy(out, *p, n);
    *p += n;
    return 1;
}

/* The archives of the patch file, or 0 when it is not one that can be used as a whole. */
static int parse(const uint8_t *p, const uint8_t *end, uint64_t patch_size) {
    char magic[8];
    if (!get(&p, end, magic, 8) || memcmp(magic, "TLPATCH1", 8) || !get(&p, end, &archive_count, 4)) return 0;
    if (archive_count > 1024 || !(archives = calloc(archive_count + 1, sizeof *archives))) return 0;
    for (uint32_t i = 0; i < archive_count; i++) {
        Archive *a = &archives[i];
        uint32_t name;
        uint64_t at = 0;
        if (!get(&p, end, &a->dev, 32) || !get(&p, end, &a->count, 4) || !get(&p, end, &name, 4)) return 0;
        if (name > 4096 || !(a->name = calloc(1, name + 1)) || !get(&p, end, a->name, name)) return 0;
        if ((size_t)(end - p) / sizeof(Extent) < a->count || !(a->extents = malloc((a->count + 1) * sizeof(Extent)))) return 0;
        if (!get(&p, end, a->extents, a->count * sizeof(Extent))) return 0;
        for (uint32_t e = 0; e < a->count; e++) {
            Extent *x = &a->extents[e];
            uint64_t limit = x->from ? patch_size : a->old_size;
            if (x->start != at || !x->length || x->from > 1 || x->source > limit || x->length > limit - x->source) return 0;
            at += x->length;
        }
        if (at != a->size) return 0;
    }
    return 1;
}

__attribute__((constructor)) static void start(void) {
    const char *path = getenv("TLMT_PATCH"), *log = getenv("TLMT_LOG");
    struct stat st;
    uint8_t head[8], *table = NULL;
    uint64_t table_size = 0;
    find_real();
    if (!path || !*path) return;
    if (log && *log) log_fd = real_open(log, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
    patch_fd = real_open(path, O_RDONLY | O_CLOEXEC);
    /* The first 8 bytes are the size of the table; the data follows it. */
    int ok = patch_fd >= 0 && !real_fstat(patch_fd, &st) && real_pread(patch_fd, head, 8, 0) == 8;
    if (ok) {
        memcpy(&table_size, head, 8);
        ok = table_size <= (uint64_t)st.st_size - 8 && table_size < (1u << 28) && (table = malloc(table_size + 1)) &&
             real_pread(patch_fd, table, table_size, 8) == (ssize_t)table_size &&
             parse(table, table + table_size, (uint64_t)st.st_size);
    }
    free(table);
    if (!ok) {
        archive_count = 0;
        note("ERROR: %s cannot be used, the game runs without mods\n", path);
    }
}

static Archive *archive_of(const struct stat *st) {
    for (uint32_t i = 0; i < archive_count; i++)
        if (archives[i].ino == (uint64_t)st->st_ino && archives[i].dev == (uint64_t)st->st_dev &&
            archives[i].old_size == (uint64_t)st->st_size)
            return &archives[i];
    return NULL;
}

static Archive *archive_fd(int fd) {
    return archive_count && fd >= 0 && fd < FDS ? atomic_load_explicit(&by_fd[fd], memory_order_acquire) : NULL;
}

static ssize_t modded_pread(Archive *a, int fd, void *buffer, size_t size, off_t offset) {
    if (offset < 0) { errno = EINVAL; return -1; }
    uint64_t at = (uint64_t)offset;
    size_t done = 0;
    if (at >= a->size || !size) return 0;
    if (size > a->size - at) size = a->size - at;
    uint32_t lo = 0, hi = a->count - 1;             /* the extent that has `at` in it */
    while (lo < hi) {
        uint32_t mid = (lo + hi + 1) / 2;
        if (a->extents[mid].start <= at) lo = mid; else hi = mid - 1;
    }
    while (done < size) {
        const Extent *x = &a->extents[lo];
        uint64_t in = at + done - x->start;
        size_t n = size - done;
        if (n > x->length - in) n = x->length - in;
        /* The system call writes into the game's memory, as it does without mods (a copy here could hit pages the
         * port watches). */
        ssize_t got = real_pread(x->from ? patch_fd : fd, (char *)buffer + done, n, (off_t)(x->source + in));
        if (got < 0 && errno == EINTR) continue;
        if (got <= 0) return done ? (ssize_t)done : got;
        if (x->from && !atomic_exchange_explicit(&a->used, 1, memory_order_relaxed))
            note("%s: modded data read\n", a->name);
        done += (size_t)got;
        if ((uint64_t)got == x->length - in) lo++;
    }
    return (ssize_t)done;
}

/* ---- the calls the port makes ---- */

static int opened(int fd) {
    struct stat st;
    if (fd >= 0 && fd < FDS && archive_count) {
        Archive *a = real_fstat(fd, &st) ? NULL : archive_of(&st);
        if (a && !atomic_exchange(&a->opened, 1)) note("%s: opened\n", a->name);
        atomic_store_explicit(&by_fd[fd], a, memory_order_release);
    }
    return fd;
}

int open(const char *path, int flags, ...) {
    mode_t mode = 0;
    if (flags & (O_CREAT | __O_TMPFILE)) {
        va_list args;
        va_start(args, flags);
        mode = va_arg(args, mode_t);
        va_end(args);
    }
    find_real();
    int saved = errno, fd = real_open(path, flags, mode);
    if (fd < 0) return fd;
    opened(fd);
    errno = saved;
    return fd;
}

int close(int fd) {
    find_real();
    if (fd >= 0 && fd < FDS) atomic_store_explicit(&by_fd[fd], NULL, memory_order_release);
    return real_close(fd);
}

ssize_t pread(int fd, void *buffer, size_t size, off_t offset) {
    Archive *a = archive_fd(fd);
    find_real();
    return a ? modded_pread(a, fd, buffer, size, offset) : real_pread(fd, buffer, size, offset);
}

ssize_t read(int fd, void *buffer, size_t size) {
    Archive *a = archive_fd(fd);
    find_real();
    if (!a) return real_read(fd, buffer, size);
    off_t at = real_lseek(fd, 0, SEEK_CUR);
    ssize_t got = at < 0 ? -1 : modded_pread(a, fd, buffer, size, at);
    if (got > 0) real_lseek(fd, at + got, SEEK_SET);
    return got;
}

off_t lseek(int fd, off_t offset, int whence) {
    Archive *a = archive_fd(fd);
    find_real();
    if (a && whence == SEEK_END) return real_lseek(fd, (off_t)a->size + offset, SEEK_SET);
    return real_lseek(fd, offset, whence);
}

int fstat(int fd, struct stat *st) {
    find_real();
    int result = real_fstat(fd, st);
    Archive *a = result ? NULL : archive_fd(fd);
    if (a) st->st_size = (off_t)a->size;
    return result;
}

int stat(const char *path, struct stat *st) {
    find_real();
    int result = real_stat(path, st);
    Archive *a = result ? NULL : archive_of(st);
    if (a) st->st_size = (off_t)a->size;
    return result;
}
