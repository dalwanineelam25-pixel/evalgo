#!/bin/sh
# Remove every EvalGo run resource from the spike VM (after a crashed test run).
orb -m evalgo-spike -u root sh -c '
docker ps -aq --filter label=evalgo.run | xargs -r docker rm -f >/dev/null
docker network ls -q --filter label=evalgo.run | xargs -r docker network rm >/dev/null
pkill -f "[t]cpdump -U -n -i nflog" || true
for t in raw filter; do
  iptables -t $t -S | grep -E "^-A .* -j EVG-" | sed "s/^-A/-D/" | while read -r r; do eval iptables -t $t $r; done
  iptables -t $t -S | grep -E "^-N EVG-" | cut -d" " -f2 | while read -r c; do iptables -t $t -F $c; iptables -t $t -X $c; done
done
echo "clean: $(docker ps -aq --filter label=evalgo.run | wc -l) containers, $(iptables -t raw -S | grep -c EVG-) raw rules"'
