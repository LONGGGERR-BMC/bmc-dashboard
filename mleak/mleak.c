/*
 * mleak.c - heap leak tracking library for C programs.
 *
 * The library interposes the C heap APIs (malloc, calloc, realloc, free and
 * the aligned allocation variants). Every tracked block carries an internal
 * header that stores the real base pointer, the requested size and the caller
 * addresses captured at allocation time. Live blocks are kept in a doubly
 * linked list and indexed by a hash table, so free() finds the header of a
 * pointer without reading memory outside the block.
 *
 * When the program exits, or when mleak_report_live() is called, the library
 * prints every block that is still allocated together with the function that
 * requested the memory. That gives both the leaked address and the function to
 * look at, which is what a leak hunt needs.
 *
 * Build and use:
 *   make                                   build libmleak.so and libmleak.a
 *   LD_PRELOAD=./libmleak.so ./your_app    preload, no change to the program
 *   gcc app.c libmleak.a -ldl -lpthread -rdynamic
 *
 * Environment variables:
 *   MLEAK_DISABLE=1    forward every call to libc, tracking is off
 *   MLEAK_QUIET=1      do not print the report when the process exits
 *   MLEAK_LOG=<file>   write the report to <file> instead of stderr
 */
//lijielong_BMC_20261209 +, add malloc leak tracking library.

#define _GNU_SOURCE

#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>
//lijielong_BMC_20261209 +, add internal interface include for the web monitor.
#include "mleak_internal.h"

/* Compile time configuration. */
#define MLEAK_MAGIC_VALUE       0x4D4C4B31ULL
#define MLEAK_DATA_ALIGN        16
#define MLEAK_HASH_INIT_SIZE    1024
#define MLEAK_HASH_LOAD_NUM     7
#define MLEAK_HASH_LOAD_DEN     10
#define MLEAK_BOOTSTRAP_SIZE    65536
#define MLEAK_SITE_MAX          128
#define MLEAK_NAME_MAX          128
#define MLEAK_OUTPUT_BUFFER     1024
#define MLEAK_SYMBOL_CACHE_SIZE 256
#define MLEAK_THREAD_CACHE_SIZE 64
#define MLEAK_THREAD_NAME_MAX   32
#define MLEAK_TOMBSTONE_PTR     ((void *)(-1))
//lijielong_BMC_20261221 +, add diagnostic policy for untracked free calls.
#define MLEAK_UNTRACKED_FREE_PASS   0
#define MLEAK_UNTRACKED_FREE_IGNORE 1
#define MLEAK_UNTRACKED_FREE_ABORT  2
#define MLEAK_UNTRACKED_FREE_LOG_MAX 16
//lijielong_BMC_20261209 +, add web monitor configuration macros.
#define MLEAK_WEB_ADDR_MAX      64
//lijielong_BMC_20261221 +, expose the debug page on all interfaces by default.
#define MLEAK_WEB_DEFAULT_ADDR  "0.0.0.0"
#define MLEAK_WEB_DEFAULT_PORT  8080U
#define MLEAK_WEB_PORT_MIN      1U
#define MLEAK_WEB_PORT_MAX      65535U

/* One tracked allocation.
 *
 * In the default mode the header is still placed right in front of the user
 * memory. In shadow mode the header is allocated separately and the user
 * pointer keeps the unmodified address returned by the real allocator.
 */
//lijielong_BMC_20261222 +, keep the user pointer addressable on its own.
typedef struct MleakBlock
{
    uint64_t ullMagic;
    void *pBase;
    /* Address handed to the program. Shadow mode stores it explicitly. */
    void *pUserPtr;
    /* Original allocation attribution. These fields survive a realloc. */
    void *pCallerAddr;
    time_t tAllocTime;
    /* Last successful realloc attribution. It stays empty for malloc/calloc. */
    void *pLastReallocAddr;
    time_t tLastReallocTime;
    long lTid;
    char acThread[MLEAK_THREAD_NAME_MAX];
    long lLastReallocTid;
    char acLastReallocThread[MLEAK_THREAD_NAME_MAX];
    size_t uiUserSize;
    size_t uiTotalSize;
    size_t uiAlignment;
    unsigned int uiReallocCount;
    struct MleakBlock *pPrev;
    struct MleakBlock *pNext;
} MleakBlock;

#define MLEAK_HEADER_SIZE \
    (((sizeof(MleakBlock) + (MLEAK_DATA_ALIGN - 1)) / MLEAK_DATA_ALIGN) * MLEAK_DATA_ALIGN)

/* One entry of the hash table that maps a user address to its block header. */
typedef struct MleakHashEntry
{
    void *pUserPtr;
    MleakBlock *pBlock;
} MleakHashEntry;

/* One allocation site of the summary section of the report. */
typedef struct MleakSite
{
    char acName[MLEAK_NAME_MAX];
    size_t uiCount;
    size_t uiBytes;
} MleakSite;

/* Direct-mapped, fixed-size symbol cache. It lives for the process lifetime and
   never allocates heap memory, so it is safe to use from report/web threads. */
typedef struct MleakSymbolCacheEntry
{
    const void *pAddr;
    char acSymbol[MLEAK_NAME_MAX];
    char acModule[MLEAK_NAME_MAX];
    size_t uiOffset;
} MleakSymbolCacheEntry;

/* Direct-mapped TID to thread-name cache. Names are read with
   pthread_getname_np at allocation time; a missing name falls back to the
   decimal TID so the JSON field is always usable. */
typedef struct MleakThreadCacheEntry
{
    long lTid;
    char acName[MLEAK_THREAD_NAME_MAX];
} MleakThreadCacheEntry;

/* Real heap functions of libc, resolved with dlsym. */
static void *(*g_pfnRealMalloc)(size_t) = NULL;
static void *(*g_pfnRealCalloc)(size_t, size_t) = NULL;
static void *(*g_pfnRealRealloc)(void *, size_t) = NULL;
static void (*g_pfnRealFree)(void *) = NULL;
static int (*g_pfnRealPosixMemalign)(void **, size_t, size_t) = NULL;
//lijielong_BMC_20261224 +, forward capacity queries for native allocations.
static size_t (*g_pfnRealUsableSize)(void *) = NULL;
static pid_t (*g_pfnRealFork)(void) = NULL;

/* State of the library. */
static MleakHashEntry *g_apHash = NULL;
static size_t g_uiHashCapacity = 0;
static size_t g_uiHashCount = 0;
static size_t g_uiHashTombCount = 0;
static MleakBlock *g_pBlockListHead = NULL;
static size_t g_uiLiveBlockCount = 0;
static size_t g_uiLiveByteCount = 0;
static size_t g_uiUntrackedCount = 0;
//lijielong_BMC_20261221 +, diagnostic policy for untracked free calls.
static int g_iUntrackedFreePolicy = MLEAK_UNTRACKED_FREE_PASS;
//lijielong_BMC_20261222 +, shadow mode keeps the real malloc pointer intact.
static int g_iShadowMode = 0;
static unsigned int g_uiUntrackedFreeLogCount = 0;
static int g_iDisabled = 0;
static int g_iQuiet = 0;
//lijielong_BMC_20261209 +, add web monitor configuration variables.
static int g_iWebEnabled = 0;
static unsigned int g_uiWebPort = MLEAK_WEB_DEFAULT_PORT;
static char g_acWebAddr[MLEAK_WEB_ADDR_MAX] = MLEAK_WEB_DEFAULT_ADDR;
static int g_iReady = 0;
//lijielong_BMC_20261224 +, allocator readiness can precede libc clock initialization.
static int g_iClockReady = 0;
static volatile int g_iResolving = 0;
static int g_iOutputFd = 2;
static volatile sig_atomic_t g_iDumpRequested = 0;

static MleakSite g_aSites[MLEAK_SITE_MAX];
static MleakSymbolCacheEntry g_aSymbolCache[MLEAK_SYMBOL_CACHE_SIZE];
static MleakThreadCacheEntry g_aThreadCache[MLEAK_THREAD_CACHE_SIZE];
static pthread_mutex_t g_tThreadCacheLock = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t g_tSymbolLock = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t g_tLock = PTHREAD_MUTEX_INITIALIZER;
/* Serialises resolver/hash bootstrap. Other threads wait instead of failing. */
static pthread_mutex_t g_tInitLock = PTHREAD_MUTEX_INITIALIZER;
/* Serialises the small static bootstrap arena. */
static pthread_mutex_t g_tBootstrapLock = PTHREAD_MUTEX_INITIALIZER;

/* Reentrancy guard: a nested call must not be tracked again.
 * The flags are volatile because the compiler must not remove the store,
 * an external call such as dlsym is allowed to reach the hooks again. */
static __thread volatile int g_iInHook = 0;
/* While a report is printed, nested allocations are forwarded without tracking. */
static __thread volatile int g_iInReport = 0;
/* Web/symbolizer threads are excluded without abusing the nested-hook guard. */
static __thread int g_iUntracked = 0;

/* Bootstrap memory, used while the real heap functions are not resolved yet. */
static char g_acBootstrap[MLEAK_BOOTSTRAP_SIZE];
static size_t g_uiBootstrapUsed = 0;

/* Save and restore the per-thread hook depth. An already-active outer hook
   must never be cleared by an inner allocator call. */
static int mleak_hook_enter(void)
{
    int iOldHook = g_iInHook;

    if (0 == iOldHook)
    {
        g_iInHook = 1;
    }
    return iOldHook;
}

static void mleak_hook_exit(int iOldHook)
{
    g_iInHook = iOldHook;
}

//lijielong_BMC_20261224 +, avoid libc time dispatch during ARM preinitialization.
/******************************************************************************
 * Function    : mleak_allocation_time
 * Description : Read wall-clock seconds without calling libc time before init.
 * Parameters  : None
 * Return      : Epoch seconds, or -1 when the clock is unavailable.
 * Notes       : SYS_clock_gettime uses two kernel longs on ARM EABI, even
 *               when userspace is built with a 64-bit time_t.
 ******************************************************************************/
static time_t mleak_allocation_time(void)
{
    if (0 != __atomic_load_n(&g_iClockReady, __ATOMIC_RELAXED))
    {
        return time(NULL);
    }

#if defined(SYS_clock_gettime)
    {
        long alTime[2] = {0, 0};
        int iSavedErrno = errno;
        long lResult = syscall(SYS_clock_gettime, CLOCK_REALTIME, alTime);

        errno = iSavedErrno;
        if (0 == lResult)
        {
            return (time_t)alTime[0];
        }
    }
#endif
    return (time_t)-1;
}

/******************************************************************************
 * Function    : mleak_output
 * Description : Write one formatted line to the report output.
 * Parameters  : pcFormat [IN] printf style format string.
 * Return      : None
 * Notes       : Uses write() so the report is not mixed with stdio buffers.
 ******************************************************************************/
static void mleak_output(const char *pcFormat, ...)
{
    char acBuffer[MLEAK_OUTPUT_BUFFER];
    va_list tArgs;
    int iLength = 0;
    ssize_t iWritten = 0;

    va_start(tArgs, pcFormat);
    iLength = vsnprintf(acBuffer, sizeof(acBuffer), pcFormat, tArgs);
    va_end(tArgs);

    if (iLength < 0)
    {
        return;
    }

    if ((size_t)iLength >= sizeof(acBuffer))
    {
        iLength = (int)sizeof(acBuffer) - 1;
    }

    iWritten = write(g_iOutputFd, acBuffer, (size_t)iLength);
    if (iWritten < 0)
    {
        return;
    }
}

//lijielong_BMC_20261209 +, add output bridge for the web monitor, see mleak_internal.h.
void mleak_log_line(const char *pcText)
{
    mleak_output("%s", pcText);
}

/******************************************************************************
 * Function    : mleak_open_log_file
 * Description : Redirect the report to a file.
 * Parameters  : pcPath [IN] Path of the report file.
 * Return      : None
 * Notes       : stderr is kept when the file cannot be opened.
 ******************************************************************************/
static void mleak_open_log_file(const char *pcPath)
{
    int iFd;

    iFd = open(pcPath, O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (iFd < 0)
    {
        return;
    }

    g_iOutputFd = iFd;
}

/******************************************************************************
 * Function    : mleak_bootstrap_alloc
 * Description : Hand out memory from a static buffer.
 * Parameters  : uiSize [IN] Number of bytes requested.
 * Return      : Pointer to the buffer, or NULL when the buffer is exhausted.
 * Notes       : Only used while dlsym resolves the real heap functions, because
 *               dlsym itself allocates memory.
 ******************************************************************************/
static void *mleak_bootstrap_alloc(size_t uiSize)
{
    void *pPtr = NULL;
    size_t uiAlignedSize = 0;

    if (uiSize > sizeof(g_acBootstrap))
    {
        return NULL;
    }

    uiAlignedSize = ((uiSize + (MLEAK_DATA_ALIGN - 1)) / MLEAK_DATA_ALIGN) * MLEAK_DATA_ALIGN;
    if (uiAlignedSize > (sizeof(g_acBootstrap) - g_uiBootstrapUsed))
    {
        return NULL;
    }

    (void)pthread_mutex_lock(&g_tBootstrapLock);
    if (uiAlignedSize > (sizeof(g_acBootstrap) - g_uiBootstrapUsed))
    {
        (void)pthread_mutex_unlock(&g_tBootstrapLock);
        return NULL;
    }

    pPtr = &g_acBootstrap[g_uiBootstrapUsed];
    g_uiBootstrapUsed += uiAlignedSize;
    memset(pPtr, 0, uiAlignedSize);
    (void)pthread_mutex_unlock(&g_tBootstrapLock);

    return pPtr;
}

/******************************************************************************
 * Function    : mleak_is_bootstrap_ptr
 * Description : Check whether a pointer belongs to the bootstrap buffer.
 * Parameters  : pPtr [IN] Pointer to test.
 * Return      : 1 when the pointer is bootstrap memory, 0 otherwise.
 * Notes       : Bootstrap memory must never be given to the real free.
 ******************************************************************************/
static int mleak_is_bootstrap_ptr(void *pPtr)
{
    uintptr_t ullAddr = (uintptr_t)pPtr;

    if (ullAddr >= (uintptr_t)&g_acBootstrap[0])
    {
        if (ullAddr < ((uintptr_t)&g_acBootstrap[0] + sizeof(g_acBootstrap)))
        {
            return 1;
        }
    }

    return 0;
}

/******************************************************************************
 * Function    : mleak_resolve_real_functions
 * Description : Look up the heap functions of libc.
 * Parameters  : None
 * Return      : 1 when the real malloc is available, 0 otherwise.
 * Notes       : dlsym allocates memory, so a nested call is served from the
 *               bootstrap buffer while the lookup is running.
 ******************************************************************************/
static int mleak_resolve_real_functions(void)
{
    if (g_pfnRealMalloc != NULL)
    {
        return 1;
    }

    /* The caller owns mleak_ensure_ready's initialization lock. Resolving is
       already marked active so nested heap calls bypass tracking. */
    g_iResolving = 1;
    g_pfnRealMalloc = (void *(*)(size_t))dlsym(RTLD_NEXT, "malloc");
    g_pfnRealCalloc = (void *(*)(size_t, size_t))dlsym(RTLD_NEXT, "calloc");
    g_pfnRealRealloc = (void *(*)(void *, size_t))dlsym(RTLD_NEXT, "realloc");
    g_pfnRealFree = (void (*)(void *))dlsym(RTLD_NEXT, "free");
    g_pfnRealPosixMemalign = (int (*)(void **, size_t, size_t))dlsym(RTLD_NEXT, "posix_memalign");
    g_pfnRealUsableSize = (size_t (*)(void *))dlsym(RTLD_NEXT, "malloc_usable_size");
    g_pfnRealFork = (pid_t (*)(void))dlsym(RTLD_NEXT, "fork");
    g_iResolving = 0;

    if (g_pfnRealMalloc == NULL)
    {
        return 0;
    }

    return 1;
}

/******************************************************************************
 * Function    : mleak_bypass_active
 * Description : Check whether a call must be forwarded without tracking.
 * Parameters  : pExisting [IN] Existing allocation for free/realloc, NULL for new memory.
 * Return      : 1 when the call must not be tracked, 0 otherwise.
 * Notes       : The lookup of the real heap functions allocates memory itself,
 *               so the calls made during that lookup must not be tracked.
 ******************************************************************************/
static int mleak_bypass_active(const void *pExisting)
{
    if (g_iUntracked != 0)
    {
        return 1;
    }

    //lijielong_BMC_20261224 M, early blocks still need lookup after tracking is disabled.
    if ((0 != g_iDisabled) && (NULL == pExisting))
    {
        return 1;
    }

    if (g_iInHook != 0)
    {
        return 1;
    }

    if (g_iInReport != 0)
    {
        return 1;
    }

    if (g_iResolving != 0)
    {
        return 1;
    }

    return 0;
}

/******************************************************************************
 * Function    : mleak_capture_thread
 * Description : Capture the current Linux TID and a bounded thread name.
 * Parameters  : plTid [OUT] Receives the TID.
 *               pcName [OUT] Receives the thread name or TID fallback.
 *               uiNameLen [IN] Capacity of pcName.
 * Return      : None
 * Notes       : pthread_getname_np is called under a small cache lock; the
 *               cache avoids repeated name lookups on hot allocation paths.
 ******************************************************************************/
static void mleak_capture_thread(long *plTid, char *pcName, size_t uiNameLen)
{
    long lTid = 0;
    size_t uiIndex = 0;
    char acLocal[MLEAK_THREAD_NAME_MAX];

    if (NULL == plTid)
    {
        return;
    }
#if defined(SYS_gettid)
    lTid = (long)syscall(SYS_gettid);
#else
    lTid = (long)getpid();
#endif
    *plTid = lTid;
    if ((NULL == pcName) || (0 == uiNameLen))
    {
        return;
    }

    uiIndex = (size_t)lTid & (MLEAK_THREAD_CACHE_SIZE - 1);
    pthread_mutex_lock(&g_tThreadCacheLock);
    if ((g_aThreadCache[uiIndex].lTid == lTid) &&
        (g_aThreadCache[uiIndex].acName[0] != '\0'))
    {
        snprintf(pcName, uiNameLen, "%s", g_aThreadCache[uiIndex].acName);
        pthread_mutex_unlock(&g_tThreadCacheLock);
        return;
    }
    pthread_mutex_unlock(&g_tThreadCacheLock);

    acLocal[0] = '\0';
    (void)pthread_getname_np(pthread_self(), acLocal, sizeof(acLocal));
    if (acLocal[0] == '\0')
    {
        snprintf(acLocal, sizeof(acLocal), "%ld", lTid);
    }

    pthread_mutex_lock(&g_tThreadCacheLock);
    g_aThreadCache[uiIndex].lTid = lTid;
    snprintf(g_aThreadCache[uiIndex].acName,
             sizeof(g_aThreadCache[uiIndex].acName), "%s", acLocal);
    pthread_mutex_unlock(&g_tThreadCacheLock);
    snprintf(pcName, uiNameLen, "%s", acLocal);
}

/******************************************************************************
 * Function    : mleak_hash_value
 * Description : Calculate the hash value of a user address.
 * Parameters  : pUserPtr [IN] Address returned to the program.
 * Return      : Hash value.
 * Notes       : The low bits of a heap address are alignment padding, so they
 *               are dropped. A finalizer then folds the high bits into the
 *               low bits; without it, 64 KiB aligned addresses can collapse
 *               into the same low bucket index.
 ******************************************************************************/
static size_t mleak_hash_value(void *pUserPtr)
{
    uint64_t ullValue = (uint64_t)(uintptr_t)pUserPtr;

    ullValue >>= 4;
    ullValue ^= ullValue >> 33;
    ullValue *= (uint64_t)0xff51afd7ed558ccdULL;
    ullValue ^= ullValue >> 33;

    return (size_t)ullValue;
}

/******************************************************************************
 * Function    : mleak_hash_insert_entry
 * Description : Insert one entry into a hash table.
 * Parameters  : apTable    [IN] Hash table.
 *               uiCapacity [IN] Number of slots of the table.
 *               pUserPtr   [IN] Address returned to the program.
 *               pBlock     [IN] Header of the block.
 * Return      : 1 on success, 0 when the table has no free slot.
 * Notes       : Linear probing is used, the table size is always a power of two.
 ******************************************************************************/
static int mleak_hash_insert_entry(MleakHashEntry *apTable, size_t uiCapacity,
                                   void *pUserPtr, MleakBlock *pBlock)
{
    size_t uiIndex = 0;

    uiIndex = mleak_hash_value(pUserPtr) & (uiCapacity - 1);
    while (apTable[uiIndex].pUserPtr != NULL)
    {
        if (apTable[uiIndex].pUserPtr == MLEAK_TOMBSTONE_PTR)
        {
            break;
        }
        uiIndex = (uiIndex + 1) & (uiCapacity - 1);
    }

    apTable[uiIndex].pUserPtr = pUserPtr;
    apTable[uiIndex].pBlock = pBlock;

    return 1;
}

/******************************************************************************
 * Function    : mleak_hash_init
 * Description : Create the hash table that maps user addresses to headers.
 * Parameters  : uiCapacity [IN] Number of slots, must be a power of two.
 * Return      : 1 on success, 0 when the memory is not available.
 * Notes       : The table memory comes from the real allocator, so it is never
 *               tracked by the library itself.
 ******************************************************************************/
static int mleak_hash_init(size_t uiCapacity)
{
    MleakHashEntry *apTable = NULL;

    if (g_pfnRealMalloc == NULL)
    {
        return 0;
    }

    apTable = (MleakHashEntry *)g_pfnRealMalloc(uiCapacity * sizeof(MleakHashEntry));
    if (apTable == NULL)
    {
        return 0;
    }

    memset(apTable, 0, uiCapacity * sizeof(MleakHashEntry));
    g_apHash = apTable;
    g_uiHashCapacity = uiCapacity;
    g_uiHashCount = 0;
    g_uiHashTombCount = 0;

    return 1;
}

/******************************************************************************
 * Function    : mleak_hash_grow
 * Description : Enlarge the hash table and reinsert all known blocks.
 * Parameters  : None
 * Return      : 1 on success, 0 when the memory is not available.
 * Notes       : The blocks themselves are not moved, only the table is rebuilt.
 ******************************************************************************/
static int mleak_hash_grow(void)
{
    MleakHashEntry *apNewTable = NULL;
    size_t uiNewCapacity = 0;
    size_t uiIndex = 0;
    size_t uiInserted = 0;

    if (g_apHash == NULL)
    {
        return mleak_hash_init(MLEAK_HASH_INIT_SIZE);
    }

    if (g_uiHashTombCount > (g_uiHashCapacity / 4))
    {
        uiNewCapacity = g_uiHashCapacity;
    }
    else
    {
        uiNewCapacity = g_uiHashCapacity * 2;
    }

    apNewTable = (MleakHashEntry *)g_pfnRealMalloc(uiNewCapacity * sizeof(MleakHashEntry));
    if (apNewTable == NULL)
    {
        return 0;
    }

    memset(apNewTable, 0, uiNewCapacity * sizeof(MleakHashEntry));
    for (uiIndex = 0; uiIndex < g_uiHashCapacity; uiIndex++)
    {
        if (g_apHash[uiIndex].pUserPtr == NULL)
        {
            continue;
        }
        if (g_apHash[uiIndex].pUserPtr == MLEAK_TOMBSTONE_PTR)
        {
            continue;
        }
        mleak_hash_insert_entry(apNewTable, uiNewCapacity, g_apHash[uiIndex].pUserPtr,
                                g_apHash[uiIndex].pBlock);
        uiInserted++;
    }

    g_pfnRealFree(g_apHash);
    g_apHash = apNewTable;
    g_uiHashCapacity = uiNewCapacity;
    g_uiHashCount = uiInserted;
    g_uiHashTombCount = 0;

    return 1;
}

/******************************************************************************
 * Function    : mleak_hash_need_grow
 * Description : Check whether the hash table is close to its limit.
 * Parameters  : None
 * Return      : 1 when the table must grow, 0 otherwise.
 * Notes       : The table is kept below 70 percent load to keep the probe
 *               sequences short.
 ******************************************************************************/
static int mleak_hash_need_grow(void)
{
    size_t uiUsed = 0;

    if (g_apHash == NULL)
    {
        return 1;
    }

    uiUsed = g_uiHashCount + g_uiHashTombCount + 1;
    if (uiUsed * MLEAK_HASH_LOAD_DEN >= g_uiHashCapacity * MLEAK_HASH_LOAD_NUM)
    {
        return 1;
    }

    return 0;
}

/******************************************************************************
 * Function    : mleak_hash_find
 * Description : Look up the header of a user address.
 * Parameters  : pUserPtr [IN] Address returned to the program.
 * Return      : Header of the block, or NULL when the address is not tracked.
 * Notes       : Only the hash table is read, so no memory outside a known
 *               block is touched.
 ******************************************************************************/
static MleakBlock *mleak_hash_find(void *pUserPtr)
{
    size_t uiIndex = 0;

    if (g_apHash == NULL)
    {
        return NULL;
    }

    uiIndex = mleak_hash_value(pUserPtr) & (g_uiHashCapacity - 1);
    while (g_apHash[uiIndex].pUserPtr != NULL)
    {
        if (g_apHash[uiIndex].pUserPtr == pUserPtr)
        {
            return g_apHash[uiIndex].pBlock;
        }
        uiIndex = (uiIndex + 1) & (g_uiHashCapacity - 1);
    }

    return NULL;
}

/******************************************************************************
 * Function    : mleak_hash_find_interior
 * Description : Find a tracked block that contains the supplied address.
 * Parameters  : pPtr [IN] Pointer passed to free().
 * Return      : Owning block, or NULL when the address is outside all blocks.
 * Notes       : Used only for diagnostics. The caller holds g_tLock while this
 *               function scans the fixed hash table. No heap memory is used.
 ******************************************************************************/
static MleakBlock *mleak_hash_find_interior(void *pPtr)
{
    size_t uiIndex = 0;
    uintptr_t ullAddr = (uintptr_t)pPtr;

    if ((NULL == g_apHash) || (0 == g_uiHashCapacity))
    {
        return NULL;
    }

    for (uiIndex = 0; uiIndex < g_uiHashCapacity; uiIndex++)
    {
        MleakHashEntry *ptEntry = &g_apHash[uiIndex];
        uintptr_t ullStart = 0;
        uintptr_t ullEnd = 0;

        if ((NULL == ptEntry->pUserPtr) ||
            (MLEAK_TOMBSTONE_PTR == ptEntry->pUserPtr) ||
            (NULL == ptEntry->pBlock))
        {
            continue;
        }

        ullStart = (uintptr_t)ptEntry->pUserPtr;
        ullEnd = ullStart + ptEntry->pBlock->uiUserSize;
        if ((ullAddr >= ullStart) && (ullAddr < ullEnd))
        {
            return ptEntry->pBlock;
        }
    }

    return NULL;
}

/******************************************************************************
 * Function    : mleak_hash_remove
 * Description : Remove the entry of a user address from the hash table.
 * Parameters  : pUserPtr [IN] Address returned to the program.
 * Return      : None
 * Notes       : The slot is marked as deleted so the probe sequence stays intact.
 ******************************************************************************/
static void mleak_hash_remove(void *pUserPtr)
{
    size_t uiIndex = 0;

    if (g_apHash == NULL)
    {
        return;
    }

    uiIndex = mleak_hash_value(pUserPtr) & (g_uiHashCapacity - 1);
    while (g_apHash[uiIndex].pUserPtr != NULL)
    {
        if (g_apHash[uiIndex].pUserPtr == pUserPtr)
        {
            size_t uiNext = (uiIndex + 1) & (g_uiHashCapacity - 1);

            /* A deleted tail slot can become empty again without breaking the
               probe chain. This prevents tombstones from accumulating during
               alloc/free churn with a stable live count. */
            if (g_apHash[uiNext].pUserPtr == NULL)
            {
                g_apHash[uiIndex].pUserPtr = NULL;
            }
            else
            {
                g_apHash[uiIndex].pUserPtr = MLEAK_TOMBSTONE_PTR;
                g_uiHashTombCount++;
            }
            g_apHash[uiIndex].pBlock = NULL;
            g_uiHashCount--;
            return;
        }
        uiIndex = (uiIndex + 1) & (g_uiHashCapacity - 1);
    }
}

/******************************************************************************
 * Function    : mleak_list_add
 * Description : Put a block at the head of the list of live blocks.
 * Parameters  : pBlock [IN] Header of the block.
 * Return      : None
 * Notes       : The caller holds the lock.
 ******************************************************************************/
static void mleak_list_add(MleakBlock *pBlock)
{
    pBlock->pPrev = NULL;
    pBlock->pNext = g_pBlockListHead;
    if (g_pBlockListHead != NULL)
    {
        g_pBlockListHead->pPrev = pBlock;
    }
    g_pBlockListHead = pBlock;
}

/******************************************************************************
 * Function    : mleak_list_remove
 * Description : Take a block out of the list of live blocks.
 * Parameters  : pBlock [IN] Header of the block.
 * Return      : None
 * Notes       : The caller holds the lock.
 ******************************************************************************/
static void mleak_list_remove(MleakBlock *pBlock)
{
    if (pBlock->pPrev != NULL)
    {
        pBlock->pPrev->pNext = pBlock->pNext;
    }
    else
    {
        g_pBlockListHead = pBlock->pNext;
    }

    if (pBlock->pNext != NULL)
    {
        pBlock->pNext->pPrev = pBlock->pPrev;
    }

    pBlock->pPrev = NULL;
    pBlock->pNext = NULL;
}

/******************************************************************************
 * Function    : mleak_align_up
 * Description : Round an address up to the next multiple of an alignment.
 * Parameters  : ullAddr     [IN] Address to round.
 *               uiAlignment [IN] Required alignment in bytes.
 * Return      : Rounded address.
 * Notes       : The alignment must be a power of two.
 ******************************************************************************/
static uintptr_t mleak_align_up(uintptr_t ullAddr, size_t uiAlignment)
{
    uintptr_t ullMask = (uintptr_t)uiAlignment - 1;

    return (ullAddr + ullMask) & ~ullMask;
}

/******************************************************************************
 * Function    : mleak_checked_alloc_size
 * Description : Calculate the real size needed for one tracked allocation.
 * Parameters  : uiUserSize  [IN] Requested user size.
 *               uiAlignment [IN] Required user-address alignment.
 *               puiTotalSize [OUT] Receives the checked real allocation size.
 * Return      : 1 when the size is valid, 0 when the calculation overflows.
 * Notes       : The header and alignment slack are included before the real
 *               allocator is called. This prevents a huge user request from
 *               wrapping size_t into a small writable allocation.
 ******************************************************************************/
static int mleak_checked_alloc_size(size_t uiUserSize, size_t uiAlignment,
                                    size_t *puiTotalSize)
{
    size_t uiMaxUserSize = 0;

    if ((0 == uiAlignment) || (0 != (uiAlignment & (uiAlignment - 1))))
    {
        return 0;
    }

    uiMaxUserSize = SIZE_MAX - MLEAK_HEADER_SIZE - (uiAlignment - 1);
    if (uiUserSize > uiMaxUserSize)
    {
        return 0;
    }

    *puiTotalSize = MLEAK_HEADER_SIZE + uiUserSize + (uiAlignment - 1);
    return 1;
}

/******************************************************************************
 * Function    : mleak_track_alloc_shadow
 * Description : Allocate a block and keep the real malloc pointer unchanged.
 * Parameters  : uiUserSize   [IN] Number of bytes the program asked for.
 *               uiAlignment  [IN] Required alignment of the user address.
 *               pCallerAddr  [IN] Address of the function that asked for it.
 * Return      : Address for the program, or NULL when the memory is not
 *               available.
 * Notes       : The user address is the unmodified result of the real
 *               allocator. The header is allocated separately and reached
 *               through the hash table, so the pointer identity stays the
 *               same as without the library. The header memory is released
 *               when the user block is freed.
 ******************************************************************************/
static void *mleak_track_alloc_shadow(size_t uiUserSize, size_t uiAlignment,
                                      void *pCallerAddr)
{
    MleakBlock *pBlock = NULL;
    void *pUserPtr = NULL;
    long lTid = 0;
    char acThread[MLEAK_THREAD_NAME_MAX];

    if (0 == uiAlignment)
    {
        uiAlignment = MLEAK_DATA_ALIGN;
    }
    if ((0 != (uiAlignment & (uiAlignment - 1))) ||
        (uiUserSize > (SIZE_MAX - uiAlignment)))
    {
        errno = ENOMEM;
        return NULL;
    }

    /* The user memory is requested with the exact size, so the address and
       the size match a run without the library. */
    if (uiAlignment > MLEAK_DATA_ALIGN)
    {
        if ((g_pfnRealPosixMemalign == NULL) ||
            (0 != g_pfnRealPosixMemalign(&pUserPtr, uiAlignment, uiUserSize)))
        {
            return NULL;
        }
    }
    else
    {
        pUserPtr = g_pfnRealMalloc(uiUserSize);
        if (pUserPtr == NULL)
        {
            return NULL;
        }
    }

    /* The header is a separate allocation. It is never visible to the
       program, so the program cannot corrupt it by writing past its buffer. */
    pBlock = g_pfnRealMalloc(sizeof(MleakBlock));
    if (pBlock == NULL)
    {
        g_pfnRealFree(pUserPtr);
        return NULL;
    }
    memset(pBlock, 0, sizeof(MleakBlock));
    pBlock->ullMagic = MLEAK_MAGIC_VALUE;
    pBlock->pBase = pUserPtr;
    pBlock->pUserPtr = pUserPtr;
    pBlock->pCallerAddr = pCallerAddr;
    pBlock->tAllocTime = mleak_allocation_time();
    pBlock->pLastReallocAddr = NULL;
    pBlock->tLastReallocTime = (time_t)0;
    mleak_capture_thread(&lTid, acThread, sizeof(acThread));
    pBlock->lTid = lTid;
    snprintf(pBlock->acThread, sizeof(pBlock->acThread), "%s", acThread);
    pBlock->lLastReallocTid = 0;
    pBlock->acLastReallocThread[0] = '\0';
    pBlock->uiUserSize = uiUserSize;
    pBlock->uiTotalSize = uiUserSize;
    pBlock->uiAlignment = uiAlignment;
    pBlock->uiReallocCount = 0;

    pthread_mutex_lock(&g_tLock);
    if ((g_apHash == NULL) || (mleak_hash_need_grow() != 0))
    {
        if ((g_apHash == NULL) || (mleak_hash_grow() == 0))
        {
            g_uiUntrackedCount++;
            pthread_mutex_unlock(&g_tLock);
            g_pfnRealFree(pBlock);
            g_pfnRealFree(pUserPtr);
            return g_pfnRealMalloc(uiUserSize);
        }
    }

    mleak_list_add(pBlock);
    mleak_hash_insert_entry(g_apHash, g_uiHashCapacity, pUserPtr, pBlock);
    g_uiHashCount++;
    g_uiLiveBlockCount++;
    g_uiLiveByteCount += uiUserSize;
    pthread_mutex_unlock(&g_tLock);

    return pUserPtr;
}

/******************************************************************************
 * Function    : mleak_track_alloc
 * Description : Allocate a block, store its header and register the block.
 * Parameters  : uiUserSize   [IN] Number of bytes the program asked for.
 *               uiAlignment  [IN] Required alignment of the user address.
 *               pCallerAddr  [IN] Address of the function that asked for it.
 * Return      : Address for the program, or NULL when the memory is not
 *               available.
 * Notes       : The header is placed right in front of the user memory, so
 *               free() can always find it. When the hash table cannot grow,
 *               the block is returned without a header and is not reported.
 ******************************************************************************/
static void *mleak_track_alloc(size_t uiUserSize, size_t uiAlignment, void *pCallerAddr)
{
    MleakBlock *pBlock = NULL;
    void *pBase = NULL;
    void *pUserPtr = NULL;
    char *pcUserAddr = NULL;
    size_t uiTotalSize = 0;
    long lTid = 0;
    char acThread[MLEAK_THREAD_NAME_MAX];

    //lijielong_BMC_20261222 +, shadow mode keeps the real malloc pointer.
    if (g_iShadowMode != 0)
    {
        return mleak_track_alloc_shadow(uiUserSize, uiAlignment, pCallerAddr);
    }

    /* Reserve room for the header, the user memory and the alignment slack. */
    if (0 == mleak_checked_alloc_size(uiUserSize, uiAlignment, &uiTotalSize))
    {
        errno = ENOMEM;
        return NULL;
    }

    pBase = g_pfnRealMalloc(uiTotalSize);
    if (pBase == NULL)
    {
        return NULL;
    }

    /* The user address is aligned, the header is stored right in front of it. */
    pcUserAddr = (char *)mleak_align_up((uintptr_t)pBase + MLEAK_HEADER_SIZE, uiAlignment);
    pUserPtr = (void *)pcUserAddr;

    /* This memory is private to the current allocation. Initialise the header
       before taking the global lock so the critical section only performs the
       hash/list insert and shared counter updates. */
    pBlock = (MleakBlock *)(pcUserAddr - MLEAK_HEADER_SIZE);
    memset(pBlock, 0, sizeof(MleakBlock));
    pBlock->ullMagic = MLEAK_MAGIC_VALUE;
    pBlock->pBase = pBase;
    pBlock->pUserPtr = pUserPtr;
    pBlock->pCallerAddr = pCallerAddr;
    pBlock->tAllocTime = mleak_allocation_time();
    pBlock->pLastReallocAddr = NULL;
    pBlock->tLastReallocTime = (time_t)0;
    mleak_capture_thread(&lTid, acThread, sizeof(acThread));
    pBlock->lTid = lTid;
    snprintf(pBlock->acThread, sizeof(pBlock->acThread), "%s", acThread);
    pBlock->lLastReallocTid = 0;
    pBlock->acLastReallocThread[0] = '\0';
    pBlock->uiReallocCount = 0;
    pBlock->uiUserSize = uiUserSize;
    pBlock->uiTotalSize = uiTotalSize;
    pBlock->uiAlignment = uiAlignment;
    //lijielong_BMC_20261210 +, remember when this block was originally allocated.
    //lijielong_BMC_20261217 +, preserve original allocation and last realloc.

    pthread_mutex_lock(&g_tLock);
    if ((g_apHash == NULL) || (mleak_hash_need_grow() != 0))
    {
        if ((g_apHash == NULL) || (mleak_hash_grow() == 0))
        {
            g_uiUntrackedCount++;
            pthread_mutex_unlock(&g_tLock);
            g_pfnRealFree(pBase);
            return g_pfnRealMalloc(uiUserSize);
        }
    }

    mleak_list_add(pBlock);
    mleak_hash_insert_entry(g_apHash, g_uiHashCapacity, pUserPtr, pBlock);
    g_uiHashCount++;
    g_uiLiveBlockCount++;
    g_uiLiveByteCount += uiUserSize;
    pthread_mutex_unlock(&g_tLock);

    return pUserPtr;
}

/******************************************************************************
 * Function    : mleak_ensure_ready
 * Description : Make sure the real heap functions and the hash table exist.
 * Parameters  : None
 * Return      : 1 when tracking is possible, 0 otherwise.
 * Notes       : Called on the first tracked allocation, because the loader can
 *               allocate before the constructor of the library runs.
 ******************************************************************************/
static int mleak_ensure_ready(void)
{
    int iReady = 0;

    if (g_iReady != 0)
    {
        return 1;
    }

    /* A nested call made by dlsym bypasses before taking this lock. Other
       threads wait here instead of receiving a spurious allocation failure. */
    (void)pthread_mutex_lock(&g_tInitLock);
    if (g_iReady != 0)
    {
        (void)pthread_mutex_unlock(&g_tInitLock);
        return 1;
    }

    if (g_iResolving != 0)
    {
        (void)pthread_mutex_unlock(&g_tInitLock);
        return 0;
    }

    g_iResolving = 1;
    iReady = mleak_resolve_real_functions();
    if (iReady != 0)
    {
        iReady = mleak_hash_init(MLEAK_HASH_INIT_SIZE);
    }
    g_iResolving = 0;

    if (iReady != 0)
    {
        g_iReady = 1;
    }
    (void)pthread_mutex_unlock(&g_tInitLock);

    return iReady;
}

//lijielong_BMC_20261224 +, never pass an inline-header user pointer to libc.
size_t malloc_usable_size(void *pPtr)
{
    MleakBlock *ptBlock = NULL;
    size_t uiSize = 0;
    int iTracked = 0;

    if ((NULL == pPtr) || (0 != mleak_is_bootstrap_ptr(pPtr)))
    {
        return 0;
    }
    if ((0 != g_iInHook) || (0 != g_iResolving) || (0 == mleak_ensure_ready()))
    {
        return 0;
    }
    pthread_mutex_lock(&g_tLock);
    ptBlock = mleak_hash_find(pPtr);
    if (NULL != ptBlock)
    {
        iTracked = 1;
        uiSize = ptBlock->uiUserSize;
    }
    pthread_mutex_unlock(&g_tLock);
    if ((0 == iTracked) && (NULL != g_pfnRealUsableSize))
    {
        return g_pfnRealUsableSize(pPtr);
    }
    return uiSize;
}

/******************************************************************************
 * Function    : mleak_get_symbol
 * Description : Resolve the function name and the module of an address.
 * Parameters  : pAddr       [IN] Address to resolve.
 *               pcSymbol    [OUT] Buffer that receives the function name.
 *               uiSymbolLen [IN] Size of the symbol buffer.
 *               pcModule    [OUT] Buffer that receives the module path.
 *               uiModuleLen [IN] Size of the module buffer.
 *               puiOffset   [OUT] Receives the offset of the address inside
 *               the module, the value addr2line expects for PIE modules.
 * Return      : None
 * Notes       : dladdr needs the executable to be linked with -rdynamic so the
 *               symbols of the main program can be resolved.
 ******************************************************************************/
void mleak_get_symbol(const void *pAddr, char *pcSymbol, size_t uiSymbolLen,
                      char *pcModule, size_t uiModuleLen, size_t *puiOffset)
{
    Dl_info tInfo;
    MleakSymbolCacheEntry *ptEntry = NULL;
    size_t uiIndex = 0;

    *puiOffset = 0;
    if ((NULL == pcSymbol) || (0 == uiSymbolLen) ||
        (NULL == pcModule) || (0 == uiModuleLen) || (NULL == puiOffset))
    {
        return;
    }

    uiIndex = mleak_hash_value((void *)pAddr) & (MLEAK_SYMBOL_CACHE_SIZE - 1);
    ptEntry = &g_aSymbolCache[uiIndex];

    pthread_mutex_lock(&g_tSymbolLock);
    if ((ptEntry->pAddr == pAddr) && (ptEntry->acSymbol[0] != '\0'))
    {
        snprintf(pcSymbol, uiSymbolLen, "%s", ptEntry->acSymbol);
        snprintf(pcModule, uiModuleLen, "%s", ptEntry->acModule);
        *puiOffset = ptEntry->uiOffset;
        pthread_mutex_unlock(&g_tSymbolLock);
        return;
    }
    pthread_mutex_unlock(&g_tSymbolLock);

    memset(&tInfo, 0, sizeof(tInfo));
    if (dladdr(pAddr, &tInfo) == 0)
    {
        snprintf(pcSymbol, uiSymbolLen, "<unknown>");
        snprintf(pcModule, uiModuleLen, "<unknown>");
        return;
    }

    if ((tInfo.dli_fbase != NULL) && ((const void *)pAddr >= tInfo.dli_fbase))
    {
        *puiOffset = (size_t)((const char *)pAddr - (const char *)tInfo.dli_fbase);
    }

    if (tInfo.dli_sname != NULL)
    {
        snprintf(pcSymbol, uiSymbolLen, "%s", tInfo.dli_sname);
    }
    else
    {
        snprintf(pcSymbol, uiSymbolLen, "<no symbol>");
    }

    if (tInfo.dli_fname != NULL)
    {
        snprintf(pcModule, uiModuleLen, "%s", tInfo.dli_fname);
    }
    else
    {
        snprintf(pcModule, uiModuleLen, "<no module>");
    }

    pthread_mutex_lock(&g_tSymbolLock);
    ptEntry->pAddr = pAddr;
    snprintf(ptEntry->acSymbol, sizeof(ptEntry->acSymbol), "%s", pcSymbol);
    snprintf(ptEntry->acModule, sizeof(ptEntry->acModule), "%s", pcModule);
    ptEntry->uiOffset = *puiOffset;
    pthread_mutex_unlock(&g_tSymbolLock);
}

/******************************************************************************
 * Function    : mleak_add_site
 * Description : Count one block for the allocation site summary.
 * Parameters  : pcName  [IN] Name of the allocation site.
 *               uiBytes [IN] Size of the block.
 * Return      : None
 * Notes       : The caller holds the lock.
 ******************************************************************************/
static void mleak_add_site(const char *pcName, size_t uiBytes)
{
    size_t uiIndex = 0;

    for (uiIndex = 0; uiIndex < MLEAK_SITE_MAX; uiIndex++)
    {
        if (g_aSites[uiIndex].acName[0] == '\0')
        {
            snprintf(g_aSites[uiIndex].acName, MLEAK_NAME_MAX, "%s", pcName);
            g_aSites[uiIndex].uiCount = 1;
            g_aSites[uiIndex].uiBytes = uiBytes;
            return;
        }

        if (strcmp(g_aSites[uiIndex].acName, pcName) == 0)
        {
            g_aSites[uiIndex].uiCount++;
            g_aSites[uiIndex].uiBytes += uiBytes;
            return;
        }
    }
}

/******************************************************************************
 * Function    : mleak_print_sites
 * Description : Print the allocation sites ordered by the number of bytes.
 * Parameters  : None
 * Return      : None
 * Notes       : The caller holds the lock.
 ******************************************************************************/
static void mleak_print_sites(void)
{
    size_t uiIndex = 0;
    size_t uiOther = 0;

    while ((uiIndex + 1 < MLEAK_SITE_MAX) &&
           (strcmp(g_aSites[uiIndex].acName, g_aSites[uiIndex + 1].acName) > 0))
    {
        MleakSite tSwap;

        tSwap = g_aSites[uiIndex];
        g_aSites[uiIndex] = g_aSites[uiIndex + 1];
        g_aSites[uiIndex + 1] = tSwap;
        uiIndex++;
    }

    mleak_output("[mleak] ----- allocation sites -----\n");
    for (uiIndex = 0; uiIndex < MLEAK_SITE_MAX; uiIndex++)
    {
        if (g_aSites[uiIndex].acName[0] == '\0')
        {
            continue;
        }
        mleak_output("[mleak] site %s blocks=%u bytes=%u\n",
                     g_aSites[uiIndex].acName,
                     (unsigned int)g_aSites[uiIndex].uiCount,
                     (unsigned int)g_aSites[uiIndex].uiBytes);
    }

    if (g_uiUntrackedCount > 0)
    {
        uiOther = g_uiUntrackedCount;
        mleak_output("[mleak] untracked allocations=%u\n", (unsigned int)uiOther);
    }
}

/******************************************************************************
 * Function    : mleak_report_live
 * Description : Print all blocks that are still allocated.
 * Parameters  : None
 * Return      : None
 * Notes       : Each entry shows the user address, the requested size and the
 *               allocation site, so the leaking function can be found by
 *               address. The report is protected by the lock.
 ******************************************************************************/
void mleak_report_live(void)
{
    MleakBlockSnapshot tSnapshot;
    char acSymbol[MLEAK_NAME_MAX];
    char acModule[MLEAK_NAME_MAX];
    char acLastSymbol[MLEAK_NAME_MAX];
    char acLastModule[MLEAK_NAME_MAX];
    size_t uiIndex = 0;
    size_t uiModuleOffset = 0;
    size_t uiLastModuleOffset = 0;
    size_t uiLiveBlocks = 0;
    size_t uiLiveBytes = 0;
    size_t uiUntracked = 0;

    if (g_iDisabled != 0)
    {
        return;
    }

    g_iInReport = 1;
    (void)mleak_get_stats(&uiLiveBlocks, &uiLiveBytes, &uiUntracked);
    memset(g_aSites, 0, sizeof(g_aSites));

    mleak_output("[mleak] ===== live allocation report =====\n");
    mleak_output("[mleak] live blocks=%u live bytes=%u\n",
                 (unsigned int)uiLiveBlocks,
                 (unsigned int)uiLiveBytes);

    if (0 != mleak_snapshot_live_blocks(uiLiveBlocks, &tSnapshot))
    {
        mleak_output("[mleak] unable to take a consistent block snapshot\n");
        mleak_output("[mleak] ===== end of report =====\n");
        g_iInReport = 0;
        return;
    }

    for (uiIndex = 0; uiIndex < tSnapshot.uiShownRows; uiIndex++)
    {
        const MleakBlockInfo *ptInfo = &tSnapshot.ptInfos[uiIndex];

        mleak_output("[mleak] LEAK #%u ptr=%p size=%u base=%p\n",
                     (unsigned int)(uiIndex + 1),
                     ptInfo->pUserPtr,
                     (unsigned int)ptInfo->uiUserSize,
                     ptInfo->pBase);

        mleak_get_symbol(ptInfo->pCallerAddr, acSymbol, sizeof(acSymbol),
                         acModule, sizeof(acModule), &uiModuleOffset);
        mleak_output("[mleak]        original caller=%p off=0x%zx func=%s module=%s\n",
                     ptInfo->pCallerAddr,
                     uiModuleOffset,
                     acSymbol,
                     acModule);
        mleak_output("[mleak]        original thread tid=%ld name=%s\n",
                     ptInfo->lTid, ptInfo->acThread);
        mleak_add_site(acSymbol, ptInfo->uiUserSize);

        if (NULL != ptInfo->pLastReallocAddr)
        {
            mleak_get_symbol(ptInfo->pLastReallocAddr, acLastSymbol,
                             sizeof(acLastSymbol), acLastModule,
                             sizeof(acLastModule), &uiLastModuleOffset);
            mleak_output("[mleak]        realloc   #%u caller=%p off=0x%zx func=%s module=%s\n",
                         ptInfo->uiReallocCount,
                         ptInfo->pLastReallocAddr,
                         uiLastModuleOffset,
                         acLastSymbol,
                         acLastModule);
            mleak_output("[mleak]        realloc   thread tid=%ld name=%s\n",
                         ptInfo->lLastReallocTid,
                         ptInfo->acLastReallocThread);
        }
    }

    mleak_print_sites();
    mleak_output("[mleak] ===== end of report =====\n");
    mleak_free_block_snapshot(&tSnapshot);
    g_iInReport = 0;
}

/******************************************************************************
 * Function    : mleak_report_stats
 * Description : Print the number of tracked blocks and the tracked bytes.
 * Parameters  : None
 * Return      : None
 * Notes       : Cheaper than the full report, useful for a debug command.
 ******************************************************************************/
void mleak_report_stats(void)
{
    pthread_mutex_lock(&g_tLock);
    mleak_output("[mleak] live blocks=%u live bytes=%u untracked=%u tracking=%s\n",
                 (unsigned int)g_uiLiveBlockCount,
                 (unsigned int)g_uiLiveByteCount,
                 (unsigned int)g_uiUntrackedCount,
                 (g_iDisabled != 0) ? "off" : "on");
    pthread_mutex_unlock(&g_tLock);
}

//lijielong_BMC_20261209 +, add stats and walk interface of the web monitor,
//lijielong_BMC_20261209 +, the interface contracts are documented in mleak_internal.h.
void mleak_set_thread_untracked(int iUntracked)
{
    g_iUntracked = iUntracked;
}

int mleak_get_stats(size_t *puiLiveBlocks, size_t *puiLiveBytes, size_t *puiUntracked)
{
    if ((NULL == puiLiveBlocks) || (NULL == puiLiveBytes) || (NULL == puiUntracked))
    {
        return -1;
    }

    pthread_mutex_lock(&g_tLock);
    *puiLiveBlocks = g_uiLiveBlockCount;
    *puiLiveBytes = g_uiLiveByteCount;
    *puiUntracked = g_uiUntrackedCount;
    pthread_mutex_unlock(&g_tLock);

    return 0;
}

size_t mleak_walk_live_blocks(MleakWalkFn pfnWalk, void *pArg, size_t uiMaxRows,
                              size_t *puiTotalRows)
{
    MleakBlock *pBlock = NULL;
    MleakBlock *pNextBlock = NULL;
    MleakBlockInfo tInfo;
    size_t uiTotal = 0;
    size_t uiShown = 0;

    if ((NULL == pfnWalk) || (NULL == puiTotalRows))
    {
        return 0;
    }

    *puiTotalRows = 0;
    pthread_mutex_lock(&g_tLock);

    /* First pass counts every live block so the caller can print a header
       with the total before the rows are streamed. */
    pBlock = g_pBlockListHead;
    while (pBlock != NULL)
    {
        uiTotal++;
        pBlock = pBlock->pNext;
    }
    *puiTotalRows = uiTotal;

    pBlock = g_pBlockListHead;
    while (pBlock != NULL)
    {
        pNextBlock = pBlock->pNext;
        if (uiShown >= uiMaxRows)
        {
            break;
        }

        //lijielong_BMC_20261224 M, allocations may predate shadow mode.
        tInfo.pUserPtr = pBlock->pUserPtr;
        tInfo.pBase = pBlock->pBase;
        tInfo.uiUserSize = pBlock->uiUserSize;
        tInfo.pCallerAddr = pBlock->pCallerAddr;
        tInfo.tAllocTime = pBlock->tAllocTime;
        tInfo.pLastReallocAddr = pBlock->pLastReallocAddr;
        tInfo.tLastReallocTime = pBlock->tLastReallocTime;
        if (0 == pfnWalk(&tInfo, pArg))
        {
            break;
        }
        uiShown++;

        pBlock = pNextBlock;
    }

    pthread_mutex_unlock(&g_tLock);

    return uiShown;
}

//lijielong_BMC_P0_20261226 +, bound full snapshots and avoid waiting on the allocator.
#define MLEAK_FULL_LOCK_NS 12000000LL
#define MLEAK_FULL_CHECK_ROWS 128U
int mleak_try_full_snapshot(MleakBlockSnapshot *ptSnapshot)
{
    MleakBlockInfo *ptRows = NULL;
    MleakBlock *ptBlock = NULL;
    struct timespec tStart;
    struct timespec tNow;
    size_t uiCount = 0;
    size_t uiIndex = 0;
    size_t uiBytes = MLEAK_FULL_LIMIT * sizeof(MleakBlockInfo);

    if ((NULL == ptSnapshot) || (NULL == g_pfnRealMalloc) || (NULL == g_pfnRealFree))
    {
        return -1;
    }
    ptRows = g_pfnRealMalloc(uiBytes);
    if (NULL == ptRows)
    {
        return -1;
    }
    /* Fault in storage before taking the lock. Do not format strings under it. */
    memset(ptRows, 0, uiBytes);
    if ((0 != clock_gettime(CLOCK_MONOTONIC, &tStart)) || (0 != pthread_mutex_trylock(&g_tLock)))
    {
        g_pfnRealFree(ptRows);
        return -1;
    }
    uiCount = g_uiLiveBlockCount;
    ptBlock = g_pBlockListHead;
    while ((NULL != ptBlock) && (uiIndex < uiCount) && (uiCount <= MLEAK_FULL_LIMIT))
    {
        MleakBlockInfo *ptRow = &ptRows[uiIndex];
        if (0 == (uiIndex % MLEAK_FULL_CHECK_ROWS))
        {
            if ((0 != clock_gettime(CLOCK_MONOTONIC, &tNow)) ||
                (((long long)(tNow.tv_sec - tStart.tv_sec) * 1000000000LL +
                  tNow.tv_nsec - tStart.tv_nsec) >= MLEAK_FULL_LOCK_NS))
            {
                break;
            }
        }
        ptRow->pBase = ptBlock->pBase;
        ptRow->pUserPtr = ptBlock->pUserPtr;
        ptRow->uiUserSize = ptBlock->uiUserSize;
        ptRow->pCallerAddr = ptBlock->pCallerAddr;
        ptRow->tAllocTime = ptBlock->tAllocTime;
        ptRow->pLastReallocAddr = ptBlock->pLastReallocAddr;
        ptRow->tLastReallocTime = ptBlock->tLastReallocTime;
        ptRow->uiReallocCount = ptBlock->uiReallocCount;
        ptRow->lTid = ptBlock->lTid;
        ptRow->lLastReallocTid = ptBlock->lLastReallocTid;
        memcpy(ptRow->acThread, ptBlock->acThread, sizeof(ptRow->acThread) - 1);
        memcpy(ptRow->acLastReallocThread, ptBlock->acLastReallocThread,
               sizeof(ptRow->acLastReallocThread) - 1);
        ptBlock = ptBlock->pNext;
        uiIndex++;
    }
    pthread_mutex_unlock(&g_tLock);
    if ((uiIndex != uiCount) || (NULL != ptBlock))
    {
        g_pfnRealFree(ptRows);
        return -1;
    }
    ptSnapshot->ptInfos = ptRows;
    ptSnapshot->uiTotalRows = uiCount;
    ptSnapshot->uiShownRows = uiCount;
    ptSnapshot->iTruncated = 0;
    return 0;
}

int mleak_snapshot_live_blocks(size_t uiMaxRows, MleakBlockSnapshot *ptSnapshot)
{
    MleakBlockInfo *ptInfos = NULL;
    MleakBlock *pBlock = NULL;
    size_t uiCapacity = 0;
    size_t uiTotal = 0;
    size_t uiShown = 0;
    size_t uiIndex = 0;

    if ((NULL == ptSnapshot) || (0 == uiMaxRows))
    {
        return -1;
    }
    if (NULL == g_pfnRealMalloc)
    {
        return -1;
    }

    memset(ptSnapshot, 0, sizeof(*ptSnapshot));

    /* Read the live count under the lock, then allocate outside it. If blocks
       arrive after the unlock, the fill phase below uses a fresh count and
       keeps the truncated flag accurate for this snapshot. */
    pthread_mutex_lock(&g_tLock);
    uiTotal = g_uiLiveBlockCount;
    pthread_mutex_unlock(&g_tLock);

    uiCapacity = (uiTotal > uiMaxRows) ? uiMaxRows : uiTotal;
    if (uiCapacity > 0)
    {
        ptInfos = (MleakBlockInfo *)g_pfnRealMalloc(uiCapacity * sizeof(*ptInfos));
        if (ptInfos == NULL)
        {
            return -1;
        }
    }

    pthread_mutex_lock(&g_tLock);
    uiTotal = g_uiLiveBlockCount;
    uiShown = (uiTotal > uiCapacity) ? uiCapacity : uiTotal;
    pBlock = g_pBlockListHead;
    while ((pBlock != NULL) && (uiIndex < uiShown))
    {
        MleakBlockInfo *ptInfo = &ptInfos[uiIndex];
        //lijielong_BMC_20261224 M, allocations may predate shadow mode.
        ptInfo->pUserPtr = pBlock->pUserPtr;
        ptInfo->pBase = pBlock->pBase;
        ptInfo->uiUserSize = pBlock->uiUserSize;
        ptInfo->pCallerAddr = pBlock->pCallerAddr;
        ptInfo->tAllocTime = pBlock->tAllocTime;
        ptInfo->pLastReallocAddr = pBlock->pLastReallocAddr;
        ptInfo->tLastReallocTime = pBlock->tLastReallocTime;
        ptInfo->lTid = pBlock->lTid;
        snprintf(ptInfo->acThread, sizeof(ptInfo->acThread), "%s",
                 pBlock->acThread);
        ptInfo->lLastReallocTid = pBlock->lLastReallocTid;
        snprintf(ptInfo->acLastReallocThread,
                 sizeof(ptInfo->acLastReallocThread), "%s",
                 pBlock->acLastReallocThread);
        ptInfo->uiReallocCount = pBlock->uiReallocCount;
        uiIndex++;
        pBlock = pBlock->pNext;
    }
    /* Use the number actually copied so metadata stays valid even if a block
       was freed between the count read and the fill. */
    uiShown = uiIndex;
    pthread_mutex_unlock(&g_tLock);

    ptSnapshot->uiTotalRows = uiTotal;
    ptSnapshot->uiShownRows = uiShown;
    ptSnapshot->iTruncated = (uiTotal > uiShown) ? 1 : 0;
    ptSnapshot->ptInfos = ptInfos;
    return 0;
}

void mleak_free_block_snapshot(MleakBlockSnapshot *ptSnapshot)
{
    if ((NULL == ptSnapshot) || (NULL == ptSnapshot->ptInfos))
    {
        return;
    }

    g_pfnRealFree(ptSnapshot->ptInfos);
    memset(ptSnapshot, 0, sizeof(*ptSnapshot));
}

/******************************************************************************
 * Function    : mleak_signal_handler
 * Description : Request a report when the program receives SIGUSR1.
 * Parameters  : iSignal [IN] Signal number.
 * Return      : None
 * Notes       : The handler only sets a flag, the report is printed by the
 *               next allocation of the program.
 ******************************************************************************/
static void mleak_signal_handler(int iSignal)
{
    (void)iSignal;
    g_iDumpRequested = 1;
}

/******************************************************************************
 * Function    : mleak_read_environment
 * Description : Read the configuration of the library from the environment.
 * Parameters  : None
 * Return      : None
 * Notes       : The variables are MLEAK_DISABLE, MLEAK_QUIET and MLEAK_LOG.
 ******************************************************************************/
static void mleak_read_environment(void)
{
    const char *pcValue = NULL;

    pcValue = getenv("MLEAK_DISABLE");
    if ((pcValue != NULL) && (pcValue[0] == '1'))
    {
        g_iDisabled = 1;
    }

    pcValue = getenv("MLEAK_QUIET");
    if ((pcValue != NULL) && (pcValue[0] == '1'))
    {
        g_iQuiet = 1;
    }

    //lijielong_BMC_20261222 +, shadow mode returns the unmodified malloc
    //pointer, which keeps pointers that are shared or freed elsewhere valid.
    pcValue = getenv("MLEAK_POINTER_MODE");
    if ((pcValue != NULL) && (0 == strcmp(pcValue, "shadow")))
    {
        g_iShadowMode = 1;
    }

    //lijielong_BMC_20261221 +, pass keeps the old behaviour, ignore is the
    //diagnostic mode used to survive invalid pool pointers, abort stops at the
    //first invalid free.
    pcValue = getenv("MLEAK_UNTRACKED_FREE");
    if ((0 == g_iDisabled) && (NULL != pcValue))
    {
        if (0 == strcmp(pcValue, "ignore"))
        {
            g_iUntrackedFreePolicy = MLEAK_UNTRACKED_FREE_IGNORE;
        }
        else if (0 == strcmp(pcValue, "abort"))
        {
            g_iUntrackedFreePolicy = MLEAK_UNTRACKED_FREE_ABORT;
        }
        else
        {
            g_iUntrackedFreePolicy = MLEAK_UNTRACKED_FREE_PASS;
        }
    }

    pcValue = getenv("MLEAK_LOG");
    if ((pcValue != NULL) && (pcValue[0] != '\0'))
    {
        mleak_open_log_file(pcValue);
    }

    //lijielong_BMC_20261209 +, read the web monitor configuration, an invalid
    //lijielong_BMC_20261209 +, port falls back to the default.
    pcValue = getenv("MLEAK_WEB");
    if ((pcValue != NULL) && (pcValue[0] == '1'))
    {
        g_iWebEnabled = 1;
    }

    pcValue = getenv("MLEAK_WEB_ADDR");
    if ((pcValue != NULL) && (pcValue[0] != '\0') &&
        (strlen(pcValue) < sizeof(g_acWebAddr)))
    {
        (void)snprintf(g_acWebAddr, sizeof(g_acWebAddr), "%s", pcValue);
    }

    pcValue = getenv("MLEAK_WEB_PORT");
    if ((pcValue != NULL) && (pcValue[0] != '\0'))
    {
        char *pcEnd = NULL;
        unsigned long ulPort = strtoul(pcValue, &pcEnd, 10);

        if ((pcEnd != pcValue) && ('\0' == *pcEnd) &&
            (MLEAK_WEB_PORT_MAX >= ulPort) && (MLEAK_WEB_PORT_MIN <= ulPort))
        {
            g_uiWebPort = (unsigned int)ulPort;
        }
    }
}

/******************************************************************************
 * Function    : mleak_report_at_exit
 * Description : Print the report when the program exits.
 * Parameters  : None
 * Return      : None
 * Notes       : MLEAK_QUIET=1 disables this report.
 ******************************************************************************/
static void mleak_report_at_exit(void)
{
    if (g_iQuiet != 0)
    {
        return;
    }

    mleak_report_live();
}

/******************************************************************************
 * Function    : mleak_fork_prepare
 * Description : Hold the library lock while the process forks.
 * Parameters  : None
 * Return      : None
 * Notes       : The lock is taken here and released in the parent and in the
 *               child, so the child never inherits a locked mutex.
 ******************************************************************************/
static void mleak_fork_prepare(void)
{
    (void)pthread_mutex_lock(&g_tLock);
    mleak_web_fork_prepare();
}

/******************************************************************************
 * Function    : mleak_fork_parent
 * Description : Release library and Web locks in the parent after a fork.
 * Parameters  : None
 * Return      : None
 * Notes       : The parent keeps its monitor threads and normal data set.
 ******************************************************************************/
static void mleak_fork_parent(void)
{
    mleak_web_fork_parent();
    (void)pthread_mutex_unlock(&g_tLock);
}

/******************************************************************************
 * Function    : mleak_fork_child
 * Description : Make fork-child state consistent without creating threads.
 * Parameters  : None
 * Return      : None
 * Notes       : This async-signal-safe handler releases locks, closes the
 *               inherited listener and marks a restart as pending. Thread
 *               creation happens after real fork returns in mleak_fork().
 ******************************************************************************/
static void mleak_fork_child(void)
{
    mleak_web_fork_child();
    (void)pthread_mutex_unlock(&g_tLock);
}

/******************************************************************************
 * Function    : fork
 * Description : Interpose fork to restart the child monitor in caller context.
 * Parameters  : None
 * Return      : Child PID in the parent, zero in the child.
 * Notes       : pthread_atfork handlers keep state consistent while real fork
 *               runs. Once real fork returns, this normal wrapper context can
 *               safely create replacement Web threads. A daemon that calls an
 *               internal libc daemon()/fork path bypassing this symbol remains
 *               a documented limitation.
 ******************************************************************************/
pid_t fork(void)
{
    pid_t tPid = -1;
    int iOldHook = mleak_hook_enter();

    if (mleak_ensure_ready() == 0)
    {
        mleak_hook_exit(iOldHook);
        errno = ENOSYS;
        return -1;
    }

    if (NULL == g_pfnRealFork)
    {
        mleak_hook_exit(iOldHook);
        errno = ENOSYS;
        return -1;
    }

    tPid = g_pfnRealFork();
    if ((0 == tPid) && (0 != g_iWebEnabled))
    {
        (void)mleak_web_restart_after_fork();
    }
    mleak_hook_exit(iOldHook);

    return tPid;
}

/******************************************************************************
 * Function    : mleak_init
 * Description : Prepare the library when the program starts.
 * Parameters  : None
 * Return      : None
 * Notes       : The report of the live blocks is printed when the program
 *               exits, unless MLEAK_QUIET is set. SIGUSR1 asks for the same
 *               report while the program is running.
 ******************************************************************************/
__attribute__((constructor)) static void mleak_init(void)
{
    struct sigaction tAction;

    //lijielong_BMC_20261224 +, libc clock dispatch is available at constructor entry.
    __atomic_store_n(&g_iClockReady, 1, __ATOMIC_RELAXED);
    mleak_read_environment();
    if (mleak_ensure_ready() == 0)
    {
        return;
    }

    //lijielong_BMC_20261224 M, preserve application handlers, masks and SIG_IGN.
    memset(&tAction, 0, sizeof(tAction));
    if ((0 == sigaction(SIGUSR1, NULL, &tAction)) && (SIG_DFL == tAction.sa_handler))
    {
        memset(&tAction, 0, sizeof(tAction));
        tAction.sa_handler = mleak_signal_handler;
        sigemptyset(&tAction.sa_mask);
        (void)sigaction(SIGUSR1, &tAction, NULL);
    }

    atexit(mleak_report_at_exit);

    //lijielong_BMC_20261209 +, start the web monitor when MLEAK_WEB=1 is set.
    if (g_iWebEnabled != 0)
    {
        (void)mleak_web_start(g_acWebAddr, g_uiWebPort);
    }

    //lijielong_BMC_20261217 M, atfork child only resets state; fork wrapper
    //restarts Web threads after real fork returns to normal caller context.
    (void)pthread_atfork(mleak_fork_prepare, mleak_fork_parent, mleak_fork_child);
}

/******************************************************************************
 * Function    : malloc
 * Description : Allocate memory and record the allocation site.
 * Parameters  : uiSize [IN] Number of bytes requested by the program.
 * Return      : Address of the memory, or NULL when the memory is not available.
 * Notes       : The address given to the program is 16 byte aligned, the
 *               header of the block is stored right in front of it.
 ******************************************************************************/
void *malloc(size_t uiSize)
{
    void *pCallerAddr = __builtin_return_address(0);
    void *pUserPtr = NULL;

    if (mleak_bypass_active(NULL) != 0)
    {
        if (g_pfnRealMalloc != NULL)
        {
            return g_pfnRealMalloc(uiSize);
        }
        return mleak_bootstrap_alloc(uiSize);
    }

    int iOldHook = mleak_hook_enter();
    if (mleak_ensure_ready() == 0)
    {
        mleak_hook_exit(iOldHook);
        errno = ENOMEM;
        return NULL;
    }

    if (g_iDumpRequested != 0)
    {
        g_iDumpRequested = 0;
        mleak_report_live();
    }

    pUserPtr = mleak_track_alloc(uiSize, MLEAK_DATA_ALIGN, pCallerAddr);
    mleak_hook_exit(iOldHook);

    return pUserPtr;
}

/******************************************************************************
 * Function    : calloc
 * Description : Allocate zeroed memory and record the allocation site.
 * Parameters  : uiCount [IN] Number of elements.
 *               uiSize  [IN] Size of one element in bytes.
 * Return      : Address of the memory, or NULL when the memory is not available.
 * Notes       : The product of the two parameters is checked for overflow. The
 *               memory is taken from the internal allocation path, so the
 *               compiler can not turn this function into a call to itself.
 ******************************************************************************/
void *calloc(size_t uiCount, size_t uiSize)
{
    size_t uiTotalSize = 0;
    void *pUserPtr = NULL;
    void *pCallerAddr = __builtin_return_address(0);

    if (mleak_bypass_active(NULL) != 0)
    {
        if (g_pfnRealCalloc != NULL)
        {
            return g_pfnRealCalloc(uiCount, uiSize);
        }
        pUserPtr = mleak_bootstrap_alloc(uiCount * uiSize);
        return pUserPtr;
    }

    uiTotalSize = uiCount * uiSize;
    if ((uiCount != 0) && (uiTotalSize / uiCount != uiSize))
    {
        errno = ENOMEM;
        return NULL;
    }

    int iOldHook = mleak_hook_enter();
    if (mleak_ensure_ready() == 0)
    {
        mleak_hook_exit(iOldHook);
        errno = ENOMEM;
        return NULL;
    }

    pUserPtr = mleak_track_alloc(uiTotalSize, MLEAK_DATA_ALIGN, pCallerAddr);
    mleak_hook_exit(iOldHook);

    if (pUserPtr != NULL)
    {
        memset(pUserPtr, 0, uiTotalSize);
    }

    return pUserPtr;
}

/******************************************************************************
 * Function    : mleak_realloc_alloc
 * Description : Allocate the new realloc block with the caller of realloc.
 * Parameters  : uiSize      [IN] New size in bytes.
 *              pCallerAddr [IN] Return address of the original realloc caller.
 * Return      : Address for the program, or NULL when memory is not available.
 * Notes       : Uses the internal tracker directly so the reported caller is
 *               the business function, not mleak's own realloc function.
 ******************************************************************************/
static void *mleak_realloc_alloc(size_t uiSize, void *pCallerAddr)
{
    void *pUserPtr = NULL;

    if (mleak_bypass_active(NULL) != 0)
    {
        if (g_pfnRealMalloc != NULL)
        {
            return g_pfnRealMalloc(uiSize);
        }
        return NULL;
    }

    int iOldHook = mleak_hook_enter();
    if (mleak_ensure_ready() == 0)
    {
        mleak_hook_exit(iOldHook);
        errno = ENOMEM;
        return NULL;
    }

    pUserPtr = mleak_track_alloc(uiSize, MLEAK_DATA_ALIGN, pCallerAddr);
    mleak_hook_exit(iOldHook);
    return pUserPtr;
}

/******************************************************************************
 * Function    : mleak_set_last_realloc
 * Description : Attach last realloc attribution to one tracked block.
 * Parameters  : pPtr [IN] User address returned by the successful allocation.
 *               pCallerAddr [IN] Return address of the realloc caller.
 *               uiCount [IN] Realloc count inherited from the old block.
 * Return      : None
 * Notes       : The original caller and time are left unchanged. This supports
 *               the dual attribution contract used by Web and API consumers.
 ******************************************************************************/
static void mleak_set_last_realloc(void *pPtr, void *pCallerAddr,
                                   unsigned int uiCount)
{
    MleakBlock *pBlock = NULL;
    long lTid = 0;
    char acThread[MLEAK_THREAD_NAME_MAX];

    mleak_capture_thread(&lTid, acThread, sizeof(acThread));
    pthread_mutex_lock(&g_tLock);
    pBlock = mleak_hash_find(pPtr);
    if (pBlock != NULL)
    {
        pBlock->pLastReallocAddr = pCallerAddr;
        pBlock->tLastReallocTime = mleak_allocation_time();
        pBlock->lLastReallocTid = lTid;
        snprintf(pBlock->acLastReallocThread,
                 sizeof(pBlock->acLastReallocThread), "%s", acThread);
        pBlock->uiReallocCount = uiCount;
    }
    pthread_mutex_unlock(&g_tLock);
}

/******************************************************************************
 * Function    : realloc
 * Description : Change the size of a block while retaining original allocation
 *               attribution and adding last realloc attribution.
 * Parameters  : pPtr  [IN] Address returned by malloc, calloc or realloc.
 *               uiSize [IN] New size in bytes.
 * Return      : Address of the memory, or NULL when the memory is not available.
 * Notes       : On allocation failure the old block and all metadata remain
 *               unchanged. On success the original caller/time survive and the
 *               last realloc caller/time identify the resize point.
 ******************************************************************************/
void *realloc(void *pPtr, size_t uiSize)
{
    MleakBlock *pOldBlock = NULL;
    MleakBlock tOldMetadata;
    void *pCallerAddr = __builtin_return_address(0);
    void *pNewUserPtr = NULL;
    size_t uiCopySize = 0;
    unsigned int uiReallocCount = 1;

    if (mleak_bypass_active(pPtr) != 0)
    {
        if (g_pfnRealRealloc != NULL)
        {
            return g_pfnRealRealloc(pPtr, uiSize);
        }
        return NULL;
    }

    if (pPtr == NULL)
    {
        pNewUserPtr = mleak_realloc_alloc(uiSize, pCallerAddr);
        if (pNewUserPtr != NULL)
        {
            mleak_set_last_realloc(pNewUserPtr, pCallerAddr, 1);
        }
        return pNewUserPtr;
    }

    if (uiSize == 0)
    {
        free(pPtr);
        return NULL;
    }

    int iOldHook = mleak_hook_enter();
    if (mleak_ensure_ready() == 0)
    {
        mleak_hook_exit(iOldHook);
        errno = ENOMEM;
        return NULL;
    }

    pthread_mutex_lock(&g_tLock);
    pOldBlock = mleak_hash_find(pPtr);
    if (pOldBlock == NULL)
    {
        pthread_mutex_unlock(&g_tLock);
        mleak_hook_exit(iOldHook);
        return g_pfnRealRealloc(pPtr, uiSize);
    }

    /* Copy metadata while the old block is still protected. */
    tOldMetadata = *pOldBlock;
    uiCopySize = pOldBlock->uiUserSize;
    if (uiSize < uiCopySize)
    {
        uiCopySize = uiSize;
    }
    uiReallocCount = pOldBlock->uiReallocCount + 1;
    pthread_mutex_unlock(&g_tLock);

    //lijielong_BMC_20261215 M, allocate the replacement block with the original
    //realloc caller, then copy data and release the old tracked block. This
    //keeps the caller in the real business module instead of libmleak.
    //lijielong_BMC_20261217 M, preserve the original allocation attribution and
    //add the last realloc attribution only after the new block is successful.
    mleak_hook_exit(iOldHook);
    pNewUserPtr = mleak_realloc_alloc(uiSize, pCallerAddr);
    if (pNewUserPtr == NULL)
    {
        /* The old pointer and metadata must remain usable. */
        return NULL;
    }
    mleak_set_last_realloc(pNewUserPtr, pCallerAddr, uiReallocCount);

    pthread_mutex_lock(&g_tLock);
    pOldBlock = mleak_hash_find(pNewUserPtr);
    if (pOldBlock != NULL)
    {
        pOldBlock->pCallerAddr = tOldMetadata.pCallerAddr;
        pOldBlock->tAllocTime = tOldMetadata.tAllocTime;
        pOldBlock->lTid = tOldMetadata.lTid;
        snprintf(pOldBlock->acThread, sizeof(pOldBlock->acThread), "%s",
                 tOldMetadata.acThread);
        /* uiReallocCount was already set by mleak_set_last_realloc. */
    }
    pthread_mutex_unlock(&g_tLock);

    if (uiCopySize > 0)
    {
        memcpy(pNewUserPtr, pPtr, uiCopySize);
    }
    free(pPtr);

    return pNewUserPtr;
}

/******************************************************************************
 * Function    : mleak_log_unexpected_free
 * Description : Log one unexpected free call with bounded output.
 * Parameters  : pcKind [IN] "interior" or "untracked".
 *               pPtr [IN] Pointer passed to free().
 *               pCaller [IN] Return address of the free caller.
 *               pOwner [IN] Copied owner address, NULL for an unknown pointer.
 *               uiOwnerSize [IN] Requested size copied under the tracker lock.
 * Return      : None
 * Notes       : This function must not allocate tracked memory because it runs
 *               inside the free hook. The log count is capped to avoid floods.
 ******************************************************************************/
static void mleak_log_unexpected_free(const char *pcKind, void *pPtr,
                                      void *pCaller, void *pOwner, size_t uiOwnerSize)
{
    char acSymbol[MLEAK_NAME_MAX];
    char acModule[MLEAK_NAME_MAX];
    size_t uiOffset = 0;

    if ((NULL == pcKind) || (NULL == pPtr))
    {
        return;
    }

    acSymbol[0] = '\0';
    acModule[0] = '\0';
    if (NULL != pCaller)
    {
        mleak_get_symbol(pCaller, acSymbol, sizeof(acSymbol),
                         acModule, sizeof(acModule), &uiOffset);
    }

    if (NULL != pOwner)
    {
        mleak_output("[mleak] free on %s pointer, %s: ptr=%p caller=%p "
                     "func=%s module=%s off=0x%zx owner=%p owner_size=%zu\n",
                     pcKind, (MLEAK_UNTRACKED_FREE_IGNORE == g_iUntrackedFreePolicy) ? "ignored" : "abort",
                     pPtr, pCaller, acSymbol, acModule, uiOffset,
                     pOwner, uiOwnerSize);
    }
    else
    {
        mleak_output("[mleak] free on %s pointer, %s: ptr=%p caller=%p "
                     "func=%s module=%s off=0x%zx\n",
                     pcKind, (MLEAK_UNTRACKED_FREE_IGNORE == g_iUntrackedFreePolicy) ? "ignored" : "abort",
                     pPtr, pCaller, acSymbol, acModule, uiOffset);
    }
}

/******************************************************************************
 * Function    : free
 * Description : Release a block and remove it from the list of live blocks.
 * Parameters  : pPtr [IN] Address returned by malloc, calloc or realloc.
 * Return      : None
 * Notes       : A pointer that is not tracked is given to the real free.
 ******************************************************************************/
void free(void *pPtr)
{
    MleakBlock *pBlock = NULL;
    MleakBlock *ptOwner = NULL;
    void *pOwner = NULL;
    size_t uiOwnerSize = 0;
    int iSeparateHeader = 0;
    int iLog = 0;
    void *pBase = NULL;
    void *pCaller = __builtin_return_address(0);

    if (pPtr == NULL)
    {
        return;
    }

    if (mleak_is_bootstrap_ptr(pPtr) != 0)
    {
        return;
    }

    if (mleak_bypass_active(pPtr) != 0)
    {
        if (g_pfnRealFree != NULL)
        {
            g_pfnRealFree(pPtr);
        }
        return;
    }

    int iOldHook = mleak_hook_enter();
    if (mleak_ensure_ready() == 0)
    {
        mleak_hook_exit(iOldHook);
        return;
    }

    pthread_mutex_lock(&g_tLock);
    pBlock = mleak_hash_find(pPtr);
    if (pBlock != NULL)
    {
        mleak_list_remove(pBlock);
        mleak_hash_remove(pPtr);
        g_uiLiveBlockCount--;
        g_uiLiveByteCount -= pBlock->uiUserSize;
        //lijielong_BMC_20261224 M, only shadow allocations use the native base as user pointer.
        pBase = pBlock->pBase;
        iSeparateHeader = (pBase == pBlock->pUserPtr);
        pBlock->ullMagic = 0;
        pthread_mutex_unlock(&g_tLock);
        g_pfnRealFree(pBase);
        //lijielong_BMC_20261222 +, shadow mode frees the separate header too.
        if (0 != iSeparateHeader)
        {
            g_pfnRealFree(pBlock);
        }
        mleak_hook_exit(iOldHook);
        return;
    }
    //lijielong_BMC_20261224 M, reserve a log slot and copy metadata before unlocking.
    if ((MLEAK_UNTRACKED_FREE_PASS != g_iUntrackedFreePolicy) &&
        (MLEAK_UNTRACKED_FREE_LOG_MAX > g_uiUntrackedFreeLogCount))
    {
        g_uiUntrackedFreeLogCount++;
        iLog = 1;
        ptOwner = mleak_hash_find_interior(pPtr);
        if (NULL != ptOwner)
        {
            pOwner = ptOwner->pUserPtr;
            uiOwnerSize = ptOwner->uiUserSize;
        }
    }
    pthread_mutex_unlock(&g_tLock);

    if (0 != iLog)
    {
        mleak_log_unexpected_free((NULL != pOwner) ? "interior" : "untracked",
                                  pPtr, pCaller, pOwner, uiOwnerSize);
    }
    if (MLEAK_UNTRACKED_FREE_IGNORE == g_iUntrackedFreePolicy)
    {
        mleak_hook_exit(iOldHook);
        return;
    }
    if (MLEAK_UNTRACKED_FREE_ABORT == g_iUntrackedFreePolicy)
    {
        mleak_hook_exit(iOldHook);
        abort();
    }

    mleak_hook_exit(iOldHook);
    g_pfnRealFree(pPtr);
}

/******************************************************************************
 * Function    : mleak_alloc_aligned
 * Description : Allocate aligned memory and record the allocation site.
 * Parameters  : uiSize      [IN] Number of bytes requested by the program.
 *               uiAlignment [IN] Required alignment in bytes.
 *               pCallerAddr [IN] Return address of the direct caller.
 * Return      : Address of the memory, or NULL when the memory is not available.
 * Notes       : The alignment slack is reserved in front of the user address,
 *               so the header of the block still sits right in front of it.
 ******************************************************************************/
static void *mleak_alloc_aligned(size_t uiSize, size_t uiAlignment, void *pCallerAddr)
{
    void *pUserPtr = NULL;

    if (mleak_bypass_active(NULL) != 0)
    {
        if (g_pfnRealPosixMemalign != NULL)
        {
            if (g_pfnRealPosixMemalign(&pUserPtr, uiAlignment, uiSize) != 0)
            {
                return NULL;
            }
            return pUserPtr;
        }
        return NULL;
    }

    int iOldHook = mleak_hook_enter();
    if (mleak_ensure_ready() == 0)
    {
        mleak_hook_exit(iOldHook);
        errno = ENOMEM;
        return NULL;
    }

    pUserPtr = mleak_track_alloc(uiSize, uiAlignment, pCallerAddr);
    mleak_hook_exit(iOldHook);

    return pUserPtr;
}

/******************************************************************************
 * Function    : posix_memalign
 * Description : Allocate aligned memory and record the allocation site.
 * Parameters  : ppPtr       [OUT] Receives the address of the memory.
 *               uiAlignment [IN] Required alignment in bytes.
 *               uiSize      [IN] Number of bytes requested by the program.
 * Return      : 0 on success, EINVAL or ENOMEM on failure.
 * Notes       : The alignment must be a power of two and a multiple of the
 *               size of a pointer. The address pointer must be valid, that is
 *               the contract of the C library.
 ******************************************************************************/
int posix_memalign(void **ppPtr, size_t uiAlignment, size_t uiSize)
{
    void *pUserPtr = NULL;
    void *pCallerAddr = __builtin_return_address(0);

    if (uiAlignment < sizeof(void *))
    {
        return EINVAL;
    }

    if ((uiAlignment % sizeof(void *)) != 0)
    {
        return EINVAL;
    }

    if ((uiAlignment & (uiAlignment - 1)) != 0)
    {
        return EINVAL;
    }

    pUserPtr = mleak_alloc_aligned(uiSize, uiAlignment, pCallerAddr);
    if (pUserPtr == NULL)
    {
        return ENOMEM;
    }

    *ppPtr = pUserPtr;

    return 0;
}

/******************************************************************************
 * Function    : memalign
 * Description : Allocate aligned memory and record the allocation site.
 * Parameters  : uiAlignment [IN] Required alignment in bytes.
 *               uiSize      [IN] Number of bytes requested by the program.
 * Return      : Address of the memory, or NULL when the memory is not available.
 * Notes       : The size of the block is rounded up to the alignment, because
 *               the C library expects that for this interface.
 ******************************************************************************/
void *memalign(size_t uiAlignment, size_t uiSize)
{
    size_t uiRoundedSize = 0;
    void *pCallerAddr = __builtin_return_address(0);

    if ((uiAlignment == 0) || ((uiAlignment & (uiAlignment - 1)) != 0))
    {
        errno = EINVAL;
        return NULL;
    }

    if (uiSize > SIZE_MAX - (uiAlignment - 1))
    {
        errno = ENOMEM;
        return NULL;
    }

    uiRoundedSize = ((uiSize + uiAlignment - 1) / uiAlignment) * uiAlignment;

    return mleak_alloc_aligned(uiRoundedSize, uiAlignment, pCallerAddr);
}

/******************************************************************************
 * Function    : aligned_alloc
 * Description : Allocate aligned memory and record the allocation site.
 * Parameters  : uiAlignment [IN] Required alignment in bytes.
 *               uiSize      [IN] Number of bytes requested by the program.
 * Return      : Address of the memory, or NULL when the memory is not available.
 * Notes       : The size is rounded up to the alignment, the C standard
 *               requires a multiple of the alignment.
 ******************************************************************************/
void *aligned_alloc(size_t uiAlignment, size_t uiSize)
{
    size_t uiRoundedSize = 0;
    void *pCallerAddr = __builtin_return_address(0);

    if ((uiAlignment == 0) || ((uiAlignment & (uiAlignment - 1)) != 0))
    {
        errno = EINVAL;
        return NULL;
    }

    if (uiSize > SIZE_MAX - (uiAlignment - 1))
    {
        errno = ENOMEM;
        return NULL;
    }

    uiRoundedSize = ((uiSize + uiAlignment - 1) / uiAlignment) * uiAlignment;

    return mleak_alloc_aligned(uiRoundedSize, uiAlignment, pCallerAddr);
}

/******************************************************************************
 * Function    : compile-time wrap aliases
 * Description : Provide __wrap_* entry points for --wrap linked applications.
 * Parameters  : None
 * Return      : None
 * Notes       : Each alias shares the body of its LD_PRELOAD counterpart, so
 *               one tracker implementation serves both injection modes. The
 *               libc functions are still resolved with dlsym(RTLD_NEXT,...).
 ******************************************************************************/
#ifdef MLEAK_COMPILE_IN

//lijielong_BMC_20261211 +, add compile-time wrap symbols for MLEAK_COMPILE_IN.
void *__wrap_malloc(size_t uiSize) __attribute__((alias("malloc")));
void *__wrap_calloc(size_t uiCount, size_t uiSize) __attribute__((alias("calloc")));
void *__wrap_realloc(void *pPtr, size_t uiSize) __attribute__((alias("realloc")));
void __wrap_free(void *pPtr) __attribute__((alias("free")));
int __wrap_posix_memalign(void **ppPtr, size_t uiAlignment, size_t uiSize)
    __attribute__((alias("posix_memalign")));

#endif
