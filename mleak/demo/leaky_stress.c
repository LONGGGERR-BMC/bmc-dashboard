/*
 * leaky_stress.c - complex test cases for the mleak library.
 *
 * The program does not use the mleak library itself, so it runs in preload
 * mode (LD_PRELOAD=./libmleak.so ./leaky_stress) and in static link mode
 * (gcc leaky_stress.c libmleak.a -ldl -lpthread -rdynamic).
 *
 * Covered cases:
 *   1. concurrent allocations of three threads, each leaks a fixed count
 *   2. a list where only every second node is freed (partial leak)
 *   3. malloc(0)
 *   4. a 256 KiB block (the mmap path of glibc)
 *   5. realloc growth chain, fully released (must not be reported)
 *   6. posix_memalign, fully released (must not be reported)
 *   7. deep call chain, the report must name the direct caller only
 *   8. raise(SIGUSR1) while running, the runtime report must appear
 *
 * Expected exit report: 17 live blocks (3 + 2 + 1 thread leaks, 8 list
 * nodes, malloc(0), the big block and the deep chain block), plus at most
 * one internal libc buffer.
 */
//lijielong_BMC_20261209 +, add complex test cases.

#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define THREAD_LOOP_COUNT 100
#define LIST_NODE_COUNT   16

struct ListTag
{
    int iValue;
    struct ListTag *pNext;
};

static char *g_apcLeakA[3];
static char *g_apcLeakB[2];
static char *g_apcLeakC[1];
static void *g_pvBigBlock = NULL;
static void *g_pvZeroBlock = NULL;
static void *g_pvDeepBlock = NULL;

/*
 * Case 1: three thread workers. The functions are not static so dladdr can
 * resolve them and the allocation sites stay separate in the report.
 * Worker A leaks 3 blocks of 64, worker B leaks 2 blocks of 128 and worker
 * C leaks 1 calloc block of 128 bytes.
 */
void *thread_a_worker(void *pvArg)
{
    int i = 0;
    char *pcBlock = NULL;

    (void)pvArg;

    for (i = 0; i < THREAD_LOOP_COUNT; i++)
    {
        pcBlock = (char *)malloc(64);
        memset(pcBlock, 0, 64);
        free(pcBlock);
    }
    for (i = 0; i < 3; i++)
    {
        pcBlock = (char *)malloc(64);
        memset(pcBlock, 0, 64);
        g_apcLeakA[i] = pcBlock;
    }
    return NULL;
}

void *thread_b_worker(void *pvArg)
{
    int i = 0;
    char *pcBlock = NULL;

    (void)pvArg;

    for (i = 0; i < THREAD_LOOP_COUNT; i++)
    {
        pcBlock = (char *)malloc(128);
        memset(pcBlock, 0, 128);
        free(pcBlock);
    }
    for (i = 0; i < 2; i++)
    {
        pcBlock = (char *)malloc(128);
        memset(pcBlock, 0, 128);
        g_apcLeakB[i] = pcBlock;
    }
    return NULL;
}

void *thread_c_worker(void *pvArg)
{
    int i = 0;
    char *pcBlock = NULL;

    (void)pvArg;

    for (i = 0; i < THREAD_LOOP_COUNT; i++)
    {
        pcBlock = (char *)calloc(4, 32);
        memset(pcBlock, 0, 128);
        free(pcBlock);
    }
    pcBlock = (char *)calloc(4, 32);
    memset(pcBlock, 0, 128);
    g_apcLeakC[0] = pcBlock;
    return NULL;
}

/* Case 5: the chain is fully released, no block of it may be reported. */
__attribute__((noinline)) static void ReallocGrowAndFree(void)
{
    char *pcBuffer = (char *)malloc(64);

    memset(pcBuffer, 0, 64);
    pcBuffer = (char *)realloc(pcBuffer, 128);
    memset(pcBuffer, 0, 128);
    pcBuffer = (char *)realloc(pcBuffer, 256);
    memset(pcBuffer, 0, 256);
    free(NULL); /* free(NULL) must be ignored silently */
    free(pcBuffer);
}

/* Case 6: released, must not be reported. */
__attribute__((noinline)) static void UseAlignedBuffer(void)
{
    void *pvBuffer = NULL;
    int iResult = 0;

    iResult = posix_memalign(&pvBuffer, 64, 256);
    if (iResult == 0)
    {
        memset(pvBuffer, 0, 256);
        free(pvBuffer);
    }
}

/* Case 3: a zero size block stays tracked and reported. */
__attribute__((noinline)) static void LeakMallocZero(void)
{
    g_pvZeroBlock = malloc(0);
    printf("stress: malloc(0) returned %p\n", g_pvZeroBlock);
}

/* Case 4: sizes above the mmap threshold take another glibc path. */
__attribute__((noinline)) static void LeakBigBlock(void)
{
    g_pvBigBlock = malloc(256 * 1024);
    memset(g_pvBigBlock, 0, 256 * 1024);
    printf("stress: big block at %p\n", g_pvBigBlock);
}

/* Case 2: 16 nodes, only every second node is freed. */
__attribute__((noinline)) static struct ListTag *BuildList(void)
{
    struct ListTag *pstHead = NULL;
    struct ListTag *pstNode = NULL;
    int i = 0;

    for (i = 0; i < LIST_NODE_COUNT; i++)
    {
        pstNode = (struct ListTag *)malloc(sizeof(struct ListTag));
        pstNode->iValue = i;
        pstNode->pNext = pstHead;
        pstHead = pstNode;
    }
    return pstHead;
}

static void FreeEverySecondNode(struct ListTag *pstHead)
{
    struct ListTag *pstNode = pstHead;
    struct ListTag *pstNext = NULL;
    int iFreed = 0;

    while (pstNode != NULL)
    {
        pstNext = pstNode->pNext;
        if ((pstNode->iValue % 2) == 0)
        {
            free(pstNode);
            iFreed++;
        }
        pstNode = pstNext;
    }
    printf("stress: freed %d of %d list nodes\n", iFreed, LIST_NODE_COUNT);
}

/*
 * Case 7: the deep chain must report chain_level3 as the caller, not main
 * or one of the intermediate frames. The functions are not static so the
 * report shows the name directly.
 */
__attribute__((noinline)) void chain_level3(void)
{
    g_pvDeepBlock = malloc(32);
    memset(g_pvDeepBlock, 0, 32);
    /* GCC turns this tiny function into a tail call of malloc, the barrier
       keeps the real call and the return address inside this function. */
    __asm__ volatile("" ::: "memory");
}

__attribute__((noinline)) void chain_level2(void)
{
    chain_level3();
    /* The barrier stops the tail call optimization, without it the return
       address of the allocation would point back into the caller. */
    __asm__ volatile("" ::: "memory");
}

__attribute__((noinline)) void chain_level1(void)
{
    chain_level2();
    __asm__ volatile("" ::: "memory");
}

/*
 * Case 8: the signal handler of the library sets a flag, the next
 * allocation prints the runtime report. The probe block itself is freed.
 */
static void TriggerRuntimeReport(void)
{
    void *pvProbe = NULL;

    printf("stress: raising SIGUSR1 for the runtime report\n");
    raise(SIGUSR1);
    pvProbe = malloc(16);
    free(pvProbe);
}

int main(void)
{
    pthread_t tThreadA = 0;
    pthread_t tThreadB = 0;
    pthread_t tThreadC = 0;
    struct ListTag *pstHead = NULL;

    /* Keep stdio buffers out of the report as far as possible. */
    setvbuf(stdout, NULL, _IONBF, 0);

    pthread_create(&tThreadA, NULL, thread_a_worker, NULL);
    pthread_create(&tThreadB, NULL, thread_b_worker, NULL);
    pthread_create(&tThreadC, NULL, thread_c_worker, NULL);
    pthread_join(tThreadA, NULL);
    pthread_join(tThreadB, NULL);
    pthread_join(tThreadC, NULL);
    printf("stress: threads done\n");

    ReallocGrowAndFree();
    UseAlignedBuffer();
    LeakMallocZero();
    LeakBigBlock();

    pstHead = BuildList();
    FreeEverySecondNode(pstHead);

    chain_level1();

    TriggerRuntimeReport();

    printf("stress: exiting, the exit report follows\n");
    return 0;
}
