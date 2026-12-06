#ifndef SIL_REGS_H
#define SIL_REGS_H

#include <stdint.h>

/*
 * Minimal STM32F4 register map for the SIL demo firmware.
 *
 * Only the peripherals the demo touches are defined: RCC, GPIOA/D, USART2,
 * CAN1, SysTick and the SCB vector-table offset.  Offsets follow RM0090.
 * This is deliberately not CubeMX/HAL: every write here is a write the SIL
 * has to model, so there is no hidden peripheral access behind a library.
 */

typedef struct {
    volatile uint32_t CR;
    volatile uint32_t PLLCFGR;
    volatile uint32_t CFGR;
    volatile uint32_t CIR;
    volatile uint32_t AHB1RSTR;
    volatile uint32_t AHB2RSTR;
    volatile uint32_t AHB3RSTR;
    uint32_t RESERVED0;
    volatile uint32_t APB1RSTR;
    volatile uint32_t APB2RSTR;
    uint32_t RESERVED1[2];
    volatile uint32_t AHB1ENR;
    volatile uint32_t AHB2ENR;
    volatile uint32_t AHB3ENR;
    uint32_t RESERVED2;
    volatile uint32_t APB1ENR;
    volatile uint32_t APB2ENR;
} RCC_TypeDef;

typedef struct {
    volatile uint32_t MODER;
    volatile uint32_t OTYPER;
    volatile uint32_t OSPEEDR;
    volatile uint32_t PUPDR;
    volatile uint32_t IDR;
    volatile uint32_t ODR;
    volatile uint32_t BSRR;
    volatile uint32_t LCKR;
    volatile uint32_t AFR[2];
} GPIO_TypeDef;

typedef struct {
    volatile uint32_t SR;
    volatile uint32_t DR;
    volatile uint32_t BRR;
    volatile uint32_t CR1;
    volatile uint32_t CR2;
    volatile uint32_t CR3;
    volatile uint32_t GTPR;
} USART_TypeDef;

typedef struct {
    volatile uint32_t TIR;
    volatile uint32_t TDTR;
    volatile uint32_t TDLR;
    volatile uint32_t TDHR;
} CAN_TxMailBox_TypeDef;

typedef struct {
    volatile uint32_t RIR;
    volatile uint32_t RDTR;
    volatile uint32_t RDLR;
    volatile uint32_t RDHR;
} CAN_RxMailBox_TypeDef;

typedef struct {
    volatile uint32_t FR1;
    volatile uint32_t FR2;
} CAN_FilterRegister_TypeDef;

typedef struct {
    volatile uint32_t MCR;
    volatile uint32_t MSR;
    volatile uint32_t TSR;
    volatile uint32_t RF0R;
    volatile uint32_t RF1R;
    volatile uint32_t IER;
    volatile uint32_t ESR;
    volatile uint32_t BTR;
    uint32_t RESERVED0[88];
    CAN_TxMailBox_TypeDef sTxMailBox[3];
    CAN_RxMailBox_TypeDef sRxMailBox[2];
    uint32_t RESERVED1[12];
    volatile uint32_t FMR;
    volatile uint32_t FM1R;
    uint32_t RESERVED2;
    volatile uint32_t FS1R;
    uint32_t RESERVED3;
    volatile uint32_t FFA1R;
    uint32_t RESERVED4;
    volatile uint32_t FA1R;
    uint32_t RESERVED5[8];
    CAN_FilterRegister_TypeDef sFilterRegister[28];
} CAN_TypeDef;

typedef struct {
    volatile uint32_t CTRL;
    volatile uint32_t LOAD;
    volatile uint32_t VAL;
    volatile uint32_t CALIB;
} SysTick_TypeDef;

typedef struct {
    uint32_t RESERVED0[2];
    volatile uint32_t VTOR;
} SCB_TypeDef;

#define RCC      ((RCC_TypeDef *)0x40023800u)
#define GPIOA    ((GPIO_TypeDef *)0x40020000u)
#define GPIOD    ((GPIO_TypeDef *)0x40020C00u)
#define USART2   ((USART_TypeDef *)0x40004400u)
#define CAN1     ((CAN_TypeDef *)0x40006400u)
#define SYSTICK  ((SysTick_TypeDef *)0xE000E010u)
#define SCB      ((SCB_TypeDef *)0xE000ED00u)

/* RCC */
#define RCC_AHB1ENR_GPIOAEN     (1u << 0)
#define RCC_AHB1ENR_GPIODEN     (1u << 3)
#define RCC_APB1ENR_USART2EN    (1u << 17)
#define RCC_APB1ENR_CAN1EN      (1u << 25)

/* USART */
#define USART_SR_TXE            (1u << 7)
#define USART_CR1_RE            (1u << 2)
#define USART_CR1_TE            (1u << 3)
#define USART_CR1_UE            (1u << 13)

/* CAN master control */
#define CAN_MCR_INRQ            (1u << 0)
#define CAN_MCR_SLEEP           (1u << 1)
#define CAN_MCR_ABOM            (1u << 6)
#define CAN_MSR_INAK            (1u << 0)
#define CAN_MSR_SLAK            (1u << 1)

/* CAN transmit status */
#define CAN_TSR_TME0            (1u << 26)
#define CAN_TSR_TME1            (1u << 27)
#define CAN_TSR_TME2            (1u << 28)

/* CAN receive FIFO 0 */
#define CAN_RF0R_FMP0_MASK      (0x3u << 0)
#define CAN_RF0R_RFOM0          (1u << 5)

/* CAN filter master */
#define CAN_FMR_FINIT           (1u << 0)

#endif
