#!/bin/sh
# busybox udhcpc calls this with the lease in the environment.
case $1 in
    deconfig)
        ip -4 addr flush dev "$interface"
        ip link set "$interface" up
        ;;
    bound|renew)
        ip -4 addr flush dev "$interface"
        ip addr add "$ip/${mask:-24}" dev "$interface"
        for gateway in $router; do
            # Some providers hand out a /32 with a gateway outside it.
            ip route add "$gateway" dev "$interface" 2>/dev/null
            ip route add default via "$gateway" dev "$interface"
            break
        done
        : >/etc/resolv.conf
        for server in $dns; do echo "nameserver $server" >>/etc/resolv.conf; done
        ;;
esac
exit 0
