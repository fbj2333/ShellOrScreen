"""Frozen workstation hardware with launch-site paths and network bindings."""
from pathlib import Path
import sys


def configuration(root, slot, *, executable="qemu-system-x86_64", firmware_dir=None,
                  network=None, socket_gid=None, accelerator="kvm", cpu_model=None):
    root = Path(root)
    disk = root / "slots" / str(slot)
    qmp = root / "runtime" / f"vm{slot}.qmp"
    monitor = root / "runtime" / f"vm{slot}.hmp"
    # VM27's saved virtio-net state requires the TAP vnet header capability.
    # A host launcher can supply an already-open TAP fd using the same backend.
    if network is None:
        network = f"tap,id=hostnet0,ifname=sos{slot},vnet_hdr=on,script=no,downscript=no"
    if accelerator not in {"kvm", "tcg"}:
        raise ValueError(f"Unsupported QEMU accelerator: {accelerator}")
    kvm = accelerator == "kvm"
    if cpu_model is None:
        cpu_model = "host,kvm=on,l3-cache=on,+hypervisor" if kvm else "max"
    dump_setting = "dump-guest-core=off," if sys.platform != "darwin" else ""
    argv = [executable, "-cpu", cpu_model,
            "-smp", "4,sockets=1,dies=1,cores=4,threads=1", "-m", "4G",
            "-machine", f"type=q35,smm=off,graphics=off,vmport=off,{dump_setting}hpet=off,accel={accelerator}",
            *(["-enable-kvm", "-global", "kvm-pit.lost_tick_policy=discard"] if kvm else []),
            "-display", f"vnc=127.0.0.1:{slot+1},websocket=127.0.0.1:{5701+slot}", "-vga", "virtio",
            "-monitor", f"unix:{monitor},server=on,wait=off",
            "-name", "qemu,debug-threads=on" if sys.platform == "darwin" else "qemu,process=qemu,debug-threads=on",
            "-serial", "mon:stdio",
            "-device", "qemu-xhci,id=xhci", "-device", "usb-tablet",
            "-netdev", network,
            "-device", "virtio-net-pci,romfile=,netdev=hostnet0,mac=02:DE:5E:9F:B5:D6,id=net0",
            "-hda", str(disk/"boot.qcow2"), "-pflash", str(disk/"uefi.rom"),
            "-object", "rng-random,id=objrng0,filename=/dev/urandom",
            "-device", "virtio-rng-pci,rng=objrng0,id=rng0,bus=pcie.0,addr=0x1c",
            "-device", "virtio-balloon-pci,id=balloon0,bus=pcie.0,addr=0x4",
            "-qmp", f"unix:{qmp},server=on,wait=off", "-S"]
    if firmware_dir is not None:
        argv += ["-L", str(firmware_dir)]
    result = {"argv": argv, "qmp": str(qmp), "log": str(root/"logs"/f"vm{slot}.log"),
              "pid_file": str(root/"runtime"/f"vm{slot}.pid")}
    if socket_gid is not None:
        result["socket_gid"] = socket_gid
    return result
