/*
 * Temporary leak probe for validating the mleak tracker on a live daemon.
 * Build as a shared object and preload it together with libmleak.so.
 * A background thread allocates one block every LEAK_INTERVAL_SEC seconds and
 * keeps the pointer forever, so the allocation appears in /api/blocks with its
 * caller symbol inside this file.
 */

#include <errno.h>
#include <pthread.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define LEAK_INTERVAL_SEC (10)
#define LEAK_BLOCK_SIZE (2048)
#define LEAK_MAX_BLOCKS (100000)

static void *g_apLeakBlocks[LEAK_MAX_BLOCKS];
static int g_iLeakCount = 0;

/******************************************************************************
 * Function    : leak_thread
 * Description : Allocate one block at a fixed interval and retain it.
 * Parameters  : pArg [IN] Unused.
 * Return      : Never returns until the block limit is reached.
 * Notes       : The pointers are kept in a static array so no free() happens.
 ******************************************************************************/
void *leak_thread(void *pArg)
{
    (void)pArg;

    while (g_iLeakCount < LEAK_MAX_BLOCKS)
    {
        sleep(LEAK_INTERVAL_SEC);
        g_apLeakBlocks[g_iLeakCount] = malloc(LEAK_BLOCK_SIZE);
        g_iLeakCount++;
        (void)write(STDERR_FILENO, "[leak_probe] allocated one block\n", 33);
    }

    return NULL;
}

/******************************************************************************
 * Function    : leak_start_thread
 * Description : Start the leak allocation thread.
 * Parameters  : None
 * Return      : None
 * Notes       : Used both at load time and in the atfork child handler.
 ******************************************************************************/
static void leak_start_thread(void)
{
    pthread_t tThread;
    int iRet;

    iRet = pthread_create(&tThread, NULL, leak_thread, NULL);
    if (iRet != 0)
    {
        (void)write(STDERR_FILENO, "[leak_probe] pthread_create failed\n", 35);
    }
    else
    {
        (void)write(STDERR_FILENO, "[leak_probe] thread started\n", 28);
    }
}

/******************************************************************************
 * Function    : leak_fork_child
 * Description : Restart the leak thread in the child of a daemonize fork.
 * Parameters  : None
 * Return      : None
 * Notes       : fork() only keeps the calling thread, so the leak thread must
 *               be recreated in the child, just like the mleak web monitor.
 ******************************************************************************/
static void leak_fork_child(void)
{
    g_iLeakCount = 0;
    leak_start_thread();
}

/******************************************************************************
 * Function    : leak_probe_init
 * Description : Start the leak thread when the probe library is loaded.
 * Parameters  : None
 * Return      : None
 * Notes       : Runs as an ELF constructor before the target's main().
 ******************************************************************************/
__attribute__((constructor)) static void leak_probe_init(void)
{
    (void)pthread_atfork(NULL, NULL, leak_fork_child);
    leak_start_thread();
}
