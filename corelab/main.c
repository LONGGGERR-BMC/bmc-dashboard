#include <pthread.h>
#include <fcntl.h>
#include <stdlib.h>
#include <unistd.h>

extern int test_crash(int mode);
static pthread_barrier_t ready;

static void *wait_worker(void *arg)
{
    if (arg == NULL)
    {
        return NULL;
    }
    pthread_barrier_wait(&ready);
    for (;;)
    {
        pause();
    }
}

static int dispatch(int mode)
{
    return test_crash(mode);
}

int main(int argc, char **argv)
{
    pthread_t worker;
    int filter;
    int count;
    int index;

    if (argv == NULL || argc != 3 || argv[1] == NULL || argv[2] == NULL)
    {
        return 2;
    }
    /* Include file-backed private segments in this fixture only. */
    filter = open("/proc/self/coredump_filter", O_WRONLY);
    if (filter < 0)
    {
        return 8;
    }
    if (write(filter, "0x37", 4) != 4)
    {
        close(filter);
        return 9;
    }
    close(filter);
    count = atoi(argv[2]);
    if (count < 1 || count > 16 || pthread_barrier_init(&ready, NULL, count) != 0)
    {
        return 3;
    }
    for (index = 1; index < count; ++index)
    {
        if (pthread_create(&worker, NULL, wait_worker, &ready) != 0)
        {
            return 4;
        }
    }
    pthread_barrier_wait(&ready);
    return dispatch(atoi(argv[1]));
}
