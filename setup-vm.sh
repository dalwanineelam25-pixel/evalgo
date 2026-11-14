#!/bin/sh
# Install Docker, gVisor and test tools in the spike VM (run once, as root,
# inside the machine: orb -m evalgo-spike -u root sh /spike/setup-vm.sh).
# Sources: https://docs.docker.com/engine/install/ubuntu/ and
# https://gvisor.dev/docs/user_guide/install/ (official apt repositories).
set -e
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq && apt-get install -y -qq ca-certificates curl gnupg
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" > /etc/apt/sources.list.d/docker.list
curl -fsSL https://gvisor.dev/archive.key | gpg --batch --yes --dearmor -o /usr/share/keyrings/gvisor-archive-keyring.gpg
echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/gvisor-archive-keyring.gpg] https://storage.googleapis.com/gvisor/releases release main" > /etc/apt/sources.list.d/gvisor.list
apt-get update -qq
apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin runsc tcpdump python3-venv
runsc install
systemctl restart docker
python3 -m venv /opt/evalgo-venv
/opt/evalgo-venv/bin/pip -q install -r /spike/requirements-dev.txt
docker build -q -t evalgo-spike/probe:local /spike/boundary/images/probe
