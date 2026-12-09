# The laptop setup

The agent's client runs in a virtual machine on the laptop, and the layer runs on the laptop itself, as your own user. The VM reaches the laptop over the private network every VM shares with its host machine, and nothing else on the laptop is reachable from the VM.

Why a VM: an agent that runs as you on the laptop can reach everything you can, including the keys, `commands/` and `shell-gate approve`. A VM, or a separate user on the laptop that holds none of that, keeps the agent behind the gate.

## Linux: KVM with libvirt

1. Create the VM with `virt-manager` or `virt-install`, on libvirt's `default` network.
2. Find the laptop's address on that network, usually `192.168.122.1` on `virbr0`:

   ```bash
   ip -4 addr show virbr0
   ```

3. Give the VM a fixed address with a DHCP reservation, so `allow_from` keeps matching after a restart. Find the VM's MAC address and current address:

   ```bash
   virsh domiflist <vm>
   virsh net-dhcp-leases default
   ```

   Then reserve it:

   ```bash
   virsh net-update default add ip-dhcp-host "<host mac='52:54:00:12:34:56' ip='192.168.122.50'/>" --live --config
   ```

4. Use them in `config.yaml`:

   ```yaml
   listen:
     address: 192.168.122.1
     allow_from: [192.168.122.50]
   ```

`virbr0` belongs to a system service that may start after your own services. The layer waits for its address for `address_wait_min` minutes, 5 by default, so starting at login works.

## macOS: UTM

1. Create the VM in UTM with the network mode **Shared Network**.
2. The Mac's address on that network is usually `192.168.64.1` on `bridge100`, which exists only while a VM runs:

   ```bash
   ifconfig bridge100
   ```

3. Give the VM a fixed address: set a static address inside the VM, such as `192.168.64.50`, with `192.168.64.1` as its gateway, or keep its DHCP address and check it after every restart.
4. Use them in `config.yaml`:

   ```yaml
   listen:
     address: 192.168.64.1
     allow_from: [192.168.64.50]
   ```

Because `bridge100` appears only when a VM starts, start the VM within `address_wait_min` minutes of the layer, or raise it, up to 60.

### Parallels and VirtualBox

- **Parallels Desktop:** the shared network's host address is shown in **Preferences, Network**, usually `10.211.55.2` on `bridge100` or `vnic0`.
- **VirtualBox:** use a **Host-only Network**; **File, Tools, Network Manager** shows the host's address, usually `192.168.56.1` on `vboxnet0`.

## TLS on a laptop

`tls: disabled` is safe only when every VM on that virtual network is yours, since another VM could pretend to be the laptop and read the token. With other VMs about, turn TLS on, as [clients.md](clients.md#tls) shows. Root on the laptop can read everything either way.

## The agent's client in the VM

Install the client in the VM, and connect it with the URL `http://<laptop address>:8750/mcp`, or `https://` with TLS, as [clients.md](clients.md) shows. Keep the token in the client's user-level settings in the VM, never in a project file.

## Trying it without a VM

For a first try only, `listen.address` may be `127.0.0.1`, with the client on the laptop itself. Startup then warns that this defeats the purpose of the gate: a client running as you can reach everything the layer can.

## Disk and backups

Turn on full-disk encryption, and keep `~/.config/shell-gate/keys/` out of backups and out of anything that syncs `~/.config`: a copied key works until it is rotated.
