#include <signal.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <unistd.h>

struct sample
{
    int id;
    int value;
};

int test_crash(int mode)
{
    volatile struct sample record;
    volatile int marker = 123456;
    volatile int divisor = 0;
    volatile char *page;
    long size;

    record.id = 731;
    record.value = marker;
    if (mode == 1)
    {
        abort();
    }
    if (mode == 2)
    {
#if defined(__x86_64__) || defined(__i386__)
        return record.value / divisor;
#else
        raise(SIGFPE);
        return divisor;
#endif
    }
    size = sysconf(_SC_PAGESIZE);
    if (size <= 0)
    {
        return 5;
    }
    page = mmap(NULL, (size_t)size, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (page == MAP_FAILED)
    {
        return 6;
    }
    *page = 1;
    return 7;
}
