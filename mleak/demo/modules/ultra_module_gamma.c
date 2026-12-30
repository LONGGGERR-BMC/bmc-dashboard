/*
 * ultra_module_gamma.c - aligned allocation leaf of the ultra complex leak demo.
 */
//lijielong_BMC_20261215 +, add multi-module ultra leak validation.

#include <stdlib.h>
#include <string.h>

void *UltraGamma_LeafAligned(size_t uiBytes)
{
    void *pBuffer = NULL;

    if (0 != posix_memalign(&pBuffer, 16, uiBytes))
    {
        return NULL;
    }
    memset(pBuffer, 0xc3, uiBytes);
    return pBuffer;
}

void *UltraGamma_Stage3(size_t uiBytes)
{
    return UltraGamma_LeafAligned(uiBytes);
}

void *UltraGamma_Stage2(size_t uiBytes)
{
    return UltraGamma_Stage3(uiBytes);
}

void *UltraGamma_Entry(size_t uiBytes)
{
    return UltraGamma_Stage2(uiBytes);
}
