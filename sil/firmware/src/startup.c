#include <stdint.h>

#include "regs.h"

extern uint32_t _estack;
extern uint32_t _sidata;
extern uint32_t _sdata;
extern uint32_t _edata;
extern uint32_t _sbss;
extern uint32_t _ebss;

int main(void);

void Reset_Handler(void);
void Default_Handler(void);
void SysTick_Handler(void);

/*
 * 16 Cortex-M system vectors + 82 STM32F4 IRQs.  Every peripheral IRQ points
 * at Default_Handler: this demo polls CAN/USART instead of using interrupts,
 * and a stray IRQ must stop the firmware visibly rather than run into a null
 * vector.
 */
__attribute__((section(".isr_vector"), used))
const void *g_vector_table[98] = {
    [0] = (const void *)&_estack,
    [1] = (const void *)Reset_Handler,
    [2] = (const void *)Default_Handler,
    [3] = (const void *)Default_Handler,
    [4] = (const void *)Default_Handler,
    [5] = (const void *)Default_Handler,
    [6] = (const void *)Default_Handler,
    [7] = (const void *)Default_Handler,
    [8] = (const void *)Default_Handler,
    [9] = (const void *)Default_Handler,
    [10] = (const void *)Default_Handler,
    [11] = (const void *)Default_Handler,
    [12] = (const void *)Default_Handler,
    [13] = (const void *)Default_Handler,
    [14] = (const void *)Default_Handler,
    [15] = (const void *)SysTick_Handler,
    [16 ... 97] = (const void *)Default_Handler,
};

void Default_Handler(void)
{
    for (;;) {
    }
}

void Reset_Handler(void)
{
    uint32_t *src = &_sidata;
    uint32_t *dst = &_sdata;

    /* Renode loads the ELF at 0x08000000; the CPU's VTOR reset value aliases
     * address 0, which is not necessarily the same memory in the emulator. */
    SCB->VTOR = 0x08000000u;

    while (dst < &_edata) {
        *dst++ = *src++;
    }
    for (dst = &_sbss; dst < &_ebss; dst++) {
        *dst = 0;
    }

    (void)main();

    for (;;) {
    }
}
