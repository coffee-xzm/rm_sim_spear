# sil_hook.py -- Renode monitor-level IronPython bridge for the SIL loop.
#
# One TCP port carries CAN frames in both directions and the lockstep command.
# Wire format, 13 bytes per record, little-endian:
#
#     u32 id | u8 len | u8[8] data
#
#   id < 0xFFFF0000   CAN frame on can1 (len = DLC)
#   id == 0xFFFF0010  RUN       data = u32 dt_us
#   id == 0xFFFF00AC  ACK       one per injected frame
#   id == 0xFFFF00AD  STEP_DONE data = u64 virtual time in us
#
# Why this hook instead of SocketCAN: it needs no root, no vcan and no kernel
# module, and it gives the host a place to call Emulation.RunFor() so the
# firmware and the plant advance by exactly the same 1 ms.  SocketCAN is still
# the right choice when a real board joins the bus (see the reference project
# in docs/hil/35 of isaac-sim-study).
#
# The firmware never knows it is in a simulation.  This hook only translates
# and records; it must not clamp, time out, or stop the motors.

import clr
import System
from System.Net import IPAddress
from System.Net.Sockets import TcpListener
from System.Threading import Thread, ThreadStart
from Antmicro.Renode.Core.CAN import CANMessageFrame
from Antmicro.Renode.Time import TimeInterval, TimeDomainsManager

ID_RUN = 0xFFFF0010
ID_ACK = 0xFFFF00AC
ID_STEP_DONE = 0xFFFF00AD
_ID_STATS = 0xFFFF0011

_st = {
    "listener": None,
    "stream": None,
    "thread": None,
    "running": False,
    "can_sent": 0,
    "can_injected": 0,
    "acks": 0,
    "steps": 0,
    "lock": System.Object(),
}


def _record(rid, data):
    b = System.Array.CreateInstance(System.Byte, 13)
    for i in range(4):
        b[i] = (rid >> (8 * i)) & 0xFF
    n = len(data)
    b[4] = n
    for i in range(8):
        b[5 + i] = int(data[i]) & 0xFF if i < n else 0
    return b


def _send(rec):
    s = _st["stream"]
    if s is None:
        return
    lock = _st["lock"]
    System.Threading.Monitor.Enter(lock)
    try:
        s.Write(rec, 0, 13)
        s.Flush()
    except Exception:
        _st["stream"] = None
    finally:
        System.Threading.Monitor.Exit(lock)


def _u32(data):
    return (int(data[0]) | (int(data[1]) << 8)
            | (int(data[2]) << 16) | (int(data[3]) << 24))


def _u64_bytes(value):
    return [(int(value) >> (8 * i)) & 0xFF for i in range(8)]


def _ack():
    _st["acks"] = (_st["acks"] + 1) & 0xFF
    _send(_record(ID_ACK, [_st["acks"]]))


def _on_can_sent(frame):
    _st["can_sent"] += 1
    _send(_record(int(frame.Id), [frame.Data[i] for i in range(len(frame.Data))]))


def _deliver(machine, handler, arg_type, arg):
    # While the machine is running, peripheral writes must be queued on the
    # emulation thread.  In lockstep we inject only while paused, so the direct
    # call is what makes the injection land before the next RunFor().
    if emulationManager.CurrentEmulation.IsStarted:
        machine.HandleTimeDomainEvent[arg_type](
            System.Action[arg_type](handler),
            arg,
            TimeDomainsManager.Instance.GetEffectiveVirtualTimeStamp(),
        )
    else:
        handler(arg)


def _virtual_us():
    elapsed = emulationManager.CurrentEmulation.MasterTimeSource.ElapsedVirtualTime
    return int(elapsed.TotalMicroseconds)


def _rx_loop():
    machine = self.Machine
    can1 = self.Machine["sysbus.can1"]
    listener = _st["listener"]

    while _st["running"]:
        try:
            client = listener.AcceptTcpClient()
        except Exception:
            break
        client.NoDelay = True
        stream = client.GetStream()
        _st["stream"] = stream
        buf = System.Array.CreateInstance(System.Byte, 13)

        while _st["running"]:
            got = 0
            while got < 13:
                try:
                    n = stream.Read(buf, got, 13 - got)
                except Exception:
                    n = 0
                if n <= 0:
                    break
                got += n
            if got < 13:
                break

            rid = (int(buf[0]) | (int(buf[1]) << 8)
                   | (int(buf[2]) << 16) | (int(buf[3]) << 24))
            n = int(buf[4])
            data = [int(buf[5 + i]) for i in range(n)]

            if rid == ID_RUN:
                dt_us = _u32(data)
                try:
                    emulationManager.CurrentEmulation.RunFor(
                        TimeInterval.FromMicroseconds(dt_us)
                    )
                except Exception as exc:
                    print("sil_hook: RunFor failed: %s" % exc)
                    break
                _st["steps"] += 1
                _send(_record(ID_STEP_DONE, _u64_bytes(_virtual_us())))
            elif rid == _ID_STATS:
                print("sil_hook: sent=%d injected=%d acks=%d steps=%d"
                      % (_st["can_sent"], _st["can_injected"],
                         _st["acks"], _st["steps"]))
                _ack()
            elif rid < 0xFFFF0000:
                payload = System.Array[System.Byte](data)
                frame = CANMessageFrame(
                    System.UInt32(rid), payload, False, False, False, False
                )
                _deliver(machine, can1.OnFrameReceived, CANMessageFrame, frame)
                _st["can_injected"] += 1
                _ack()
            else:
                print("sil_hook: unknown record 0x%08x" % rid)
                _ack()

        _st["stream"] = None
        try:
            client.Close()
        except Exception:
            pass


def mc_sil_hook_start(port=3600):
    can1 = self.Machine["sysbus.can1"]
    can1.FrameSent += _on_can_sent

    listener = TcpListener(IPAddress.Loopback, int(port))
    listener.Start()
    _st["listener"] = listener
    _st["running"] = True

    thread = Thread(ThreadStart(_rx_loop))
    thread.IsBackground = True
    thread.Start()
    _st["thread"] = thread
    print("sil_hook: listening on 127.0.0.1:%d; can1.FrameSent hooked" % int(port))


def mc_sil_hook_stats():
    print("sil_hook: sent=%d injected=%d acks=%d steps=%d client=%s"
          % (_st["can_sent"], _st["can_injected"], _st["acks"], _st["steps"],
             _st["stream"] is not None))
