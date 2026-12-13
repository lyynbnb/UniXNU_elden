"""Reproduce Elden's qualified bridge edits from the pinned Pagani source."""
import hashlib
from BridgeCompletion import prepare as complete

def prepare(c_bytes, h_bytes):
    if hashlib.sha256(c_bytes).hexdigest()!='36f976a64ad1b7b5cc6030b7582175afbebe2a38bc6c48e7e9e51eb47624b5eb':
        raise ValueError('Unexpected original bridge source')
    if hashlib.sha256(h_bytes).hexdigest()!='4a6543cc06257a32c8e9f0fbb863039cd82542aa26a6f59acc85d7e9c622c504':
        raise ValueError('Unexpected original bridge header')
    text=c_bytes.decode()
    def replace(old,new):
        nonlocal text
        if text.count(old)!=1:raise ValueError('Bridge edit is ambiguous')
        text=text.replace(old,new)
    replace('    if (opcode == PbOpErroneousData) stack_ready(b, now);',
            '    b->pending_opcode = opcode; /* ready requires a successful real reply */')
    replace('    b->pending_at = now;\n    if (opcode == PbOpReset)',
            '    if (!b->pending || b->pending_opcode != opcode) return 1; /* stale reply never settles another command */\n'
            '    b->pending_at = now;\n'
            '    if (!status && f[1] == PbEvtCommandComplete && opcode == PbOpErroneousData) stack_ready(b, now);\n'
            '    if (opcode == PbOpReset)')
    replace('    } else if (b->client) {','    } else if (b->client || b->pending || b->own_reset || ring_used(&b->to_uart)) {')
    replace('    const uint32_t bytes = ring_peek(&b->to_uart, b->out);',
            '    uint32_t bytes = ring_peek(&b->to_uart, b->out);\n'
            '    if (bytes && b->out[0] == PbH4Cmd && b->pending &&\n'
            '        (uint16_t)(b->out[1] | (uint16_t)b->out[2] << 8) != PbOpHostCompleted) bytes = 0;')
    replace('        if (!got) break;',
            '        if (got > sizeof b->in) {lock(b); trip(b, PbGuardWrite); unlock(b); break;}\n        if (!got) break;')
    replace('    else if (ring_used(&b->to_uart)) sleep_ms = 0;',
            '    else if (ring_used(&b->to_uart)) sleep_ms = b->pending ? PbBridgeBusyPollMs : 0;')
    replace('    b->client = 0;\n    ring_clear(&b->to_client);\n    ring_clear(&b->to_uart);',
            '    b->client = 0;\n'
            '    pb_h4_tx_reset(&b->from_client);\n'
            '    b->pending = 0;\n'
            '    b->pending_opcode = 0;\n'
            '    ring_clear(&b->to_client);\n'
            '    ring_clear(&b->to_uart);')
    header=h_bytes.decode()
    if header.count('    uint32_t pending;')!=1:raise ValueError('Bridge header edit is ambiguous')
    header=header.replace('    uint32_t pending;','    uint16_t pending_opcode;\n    uint32_t pending;')
    if hashlib.sha256(header.encode()).hexdigest()!='762c5dd0335f2c062ba1a191868ddce597280793da0eb1a148a5f76f73f91c24':
        raise ValueError('Derived bridge header differs')
    header=header.replace('    uint32_t pending;','    uint32_t pending;\n    uint8_t le_mask_fix;\n    uint8_t le_scan_coex;',1)
    c_out=complete(text.encode()).decode('utf-8')
    def replace_ibs(old,new):
        nonlocal c_out
        if c_out.count(old)!=1:raise ValueError('Bridge IBS edit is ambiguous: '+old[:80])
        c_out=c_out.replace(old,new,1)
    replace_ibs(
        '    /* 成帧已经保证了包的长度，这里只有回和不回两种 */',
        '    if (b->le_mask_fix && p[0] == PbH4Cmd && bytes == 12u && p[1] == 0x01u && p[2] == 0x20u && p[3] == 0x08u) {\n'
        '        b->from_client.buf[4] |= 0x7fu; b->from_client.buf[5] |= 0xfau;\n'
        '        b->from_client.buf[6] |= 0x86u; b->from_client.buf[9] &= (uint8_t)~0x01u;\n'
        '    }\n'
        '    if (b->le_mask_fix && p[0] == PbH4Cmd && bytes == 11u && p[1] == 0x35u && p[2] == 0x20u && p[3] == 0x07u) {\n'
        '        /* A-03: WCN7861 rejects LE_Set_Advertising_Set_Random_Address (0x2035) with status=0x42;\n'
        '         * synthesize a clean Command Complete (status=0x00) when gated by elden-bt-le-fix=1. */\n'
        '        static const uint8_t cc2035[7] = { 0x04u, PbEvtCommandComplete, 0x04u, 0x01u, 0x35u, 0x20u, 0x00u };\n'
        '        answer(b, cc2035, sizeof cc2035);\n'
        '        return;\n'
        '    }\n'
        '    if (b->le_scan_coex && p[0] == PbH4Cmd) {\n'
        '        /* QcaBluetooth PR #7: cap 2.4 GHz coex LE scan window <= 10 ms (16 slots) and <=10% passive / <=20% active duty. */\n'
        '        const uint16_t op = (uint16_t)(p[1] | ((uint16_t)p[2] << 8));\n'
        '        if (op == 0x200Bu && bytes == 11u && p[3] == 7u) {\n'
        '            const uint8_t scan_type = b->from_client.buf[4];\n'
        '            uint16_t itv = (uint16_t)(b->from_client.buf[5] | ((uint16_t)b->from_client.buf[6] << 8));\n'
        '            uint16_t win = (uint16_t)(b->from_client.buf[7] | ((uint16_t)b->from_client.buf[8] << 8));\n'
        '            if (win > 16u) win = 16u;\n'
        '            const uint32_t min_itv = (uint32_t)win * (scan_type == 0u ? 10u : 5u);\n'
        '            if (itv < min_itv) itv = (uint16_t)(min_itv > 0x4000u ? 0x4000u : min_itv);\n'
        '            b->from_client.buf[5] = (uint8_t)(itv & 0xffu);\n'
        '            b->from_client.buf[6] = (uint8_t)(itv >> 8);\n'
        '            b->from_client.buf[7] = (uint8_t)(win & 0xffu);\n'
        '            b->from_client.buf[8] = (uint8_t)(win >> 8);\n'
        '        } else if (op == 0x2041u && bytes >= 7u && p[3] >= 3u) {\n'
        '            const uint8_t phys = b->from_client.buf[6];\n'
        '            unsigned off = 7u;\n'
        '            for (unsigned bit = 0u; bit < 3u; ++bit) {\n'
        '                if (!(phys & (1u << bit))) continue;\n'
        '                if (off + 5u > bytes) break;\n'
        '                const uint8_t scan_type = b->from_client.buf[off];\n'
        '                uint16_t itv = (uint16_t)(b->from_client.buf[off + 1u] | ((uint16_t)b->from_client.buf[off + 2u] << 8));\n'
        '                uint16_t win = (uint16_t)(b->from_client.buf[off + 3u] | ((uint16_t)b->from_client.buf[off + 4u] << 8));\n'
        '                if (win > 16u) win = 16u;\n'
        '                const uint32_t min_itv = (uint32_t)win * (scan_type == 0u ? 10u : 5u);\n'
        '                if (itv < min_itv) itv = (uint16_t)(min_itv > 0xffffu ? 0xffffu : min_itv);\n'
        '                b->from_client.buf[off + 1u] = (uint8_t)(itv & 0xffu);\n'
        '                b->from_client.buf[off + 2u] = (uint8_t)(itv >> 8);\n'
        '                b->from_client.buf[off + 3u] = (uint8_t)(win & 0xffu);\n'
        '                b->from_client.buf[off + 4u] = (uint8_t)(win >> 8);\n'
        '                off += 5u;\n'
        '            }\n'
        '        }\n'
        '    }\n'
        '    /* 成帧已经保证了包的长度，这里只有回和不回两种 */')
    replace_ibs(
        '        b->up_at = b->active_at = now;',
        '        b->up_at = b->active_at = now;\n'
        '        if (b->ibs.sleep_enabled) { b->ibs.tx = PbIbsAwake; b->ibs.idle_at = now + PbIbsIdleMs; }')
    replace_ibs(
        '    if (bytes) {\n'
        '        ring_drop(&b->to_uart, bytes);\n'
        '        io->wake_room(io->ctx);\n'
        '    }\n'
        '    unlock(b);\n'
        '    if (bytes) {\n'
        '        /* 这里写的时候不取串口：单线程，靠 RFR 硬件流控顶住，一包在 8 Mbps 下不到 1.5 ms */\n'
        '        const int rc = io->uart_write(io->ctx, b->out, bytes, PbBridgeWriteMs);\n'
        '        const uint64_t now = now_ms(b);\n'
        '        lock(b);\n'
        '        if (rc) trip(b, PbGuardWrite);\n'
        '        else after_write(b, now);\n'
        '        unlock(b);\n'
        '        moved = 1;\n'
        '    }',
        '    uint8_t ibs_tx_byte = 0;\n'
        '    if (bytes && b->ibs.sleep_enabled) {\n'
        '        const unsigned act = pb_ibs_want_tx(&b->ibs, now_ms(b));\n'
        '        if (!(act & PbIbsTxReady)) {\n'
        '            bytes = 0;\n'
        '            if (act & PbIbsSendWake) ibs_tx_byte = PbIbsWake;\n'
        '        }\n'
        '    }\n'
        '    if (bytes) {\n'
        '        ring_drop(&b->to_uart, bytes);\n'
        '        io->wake_room(io->ctx);\n'
        '    }\n'
        '    unlock(b);\n'
        '    if (ibs_tx_byte) {\n'
        '        const int rc = io->uart_write(io->ctx, &ibs_tx_byte, 1, PbBridgeWriteMs);\n'
        '        if (rc) { lock(b); trip(b, PbGuardWrite); unlock(b); }\n'
        '        moved = 1;\n'
        '    }\n'
        '    if (bytes) {\n'
        '        /* 这里写的时候不取串口：单线程，靠 RFR 硬件流控顶住，一包在 8 Mbps 下不到 1.5 ms */\n'
        '        const int rc = io->uart_write(io->ctx, b->out, bytes, PbBridgeWriteMs);\n'
        '        const uint64_t now = now_ms(b);\n'
        '        lock(b);\n'
        '        if (rc) trip(b, PbGuardWrite);\n'
        '        else { after_write(b, now); if (b->ibs.sleep_enabled) pb_ibs_tx_done(&b->ibs, now); }\n'
        '        unlock(b);\n'
        '        moved = 1;\n'
        '    }')
    replace_ibs(
        '    if (b->link == PbLinkUp) check_guards(b, now);\n'
        '    if (b->link != PbLinkUp) sleep_ms = PbBridgeStop;',
        '    uint8_t ibs_tick_byte = 0;\n'
        '    if (b->link == PbLinkUp && b->ibs.sleep_enabled) {\n'
        '        if (!b->ready || b->pending || ring_used(&b->to_uart) || b->own_reset) {\n'
        '            if (b->ibs.tx == PbIbsAwake) b->ibs.idle_at = now + PbIbsIdleMs;\n'
        '        }\n'
        '        const unsigned act = pb_ibs_tick(&b->ibs, now);\n'
        '        if (act & PbIbsFailed) {\n'
        '            /* Auto-fuse: never trip PbGuard or break bluetoothd if wake ACK times out. */\n'
        '            b->ibs.sleep_enabled = 0;\n'
        '            b->ibs.tx = PbIbsAwake;\n'
        '        } else if (act & PbIbsSendWake) {\n'
        '            ibs_tick_byte = PbIbsWake;\n'
        '        } else if (act & PbIbsSendSleep) {\n'
        '            ibs_tick_byte = PbIbsSleep;\n'
        '        }\n'
        '    }\n'
        '    if (ibs_tick_byte) {\n'
        '        unlock(b);\n'
        '        const int rc = io->uart_write(io->ctx, &ibs_tick_byte, 1, PbBridgeWriteMs);\n'
        '        lock(b);\n'
        '        if (rc) trip(b, PbGuardWrite);\n'
        '        else moved = 1;\n'
        '    }\n'
        '    if (b->link == PbLinkUp) check_guards(b, now);\n'
        '    if (b->link != PbLinkUp) sleep_ms = PbBridgeStop;\n'
        '    else if (b->ibs.sleep_enabled && b->ibs.tx == PbIbsWaking) sleep_ms = PbBridgeBusyPollMs;')
    return c_out.encode('utf-8'),header.encode()
