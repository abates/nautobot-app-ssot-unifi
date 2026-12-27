# -------------------------------------------------------------------------------------
# Nautobot App Developement Dockerfile Template
# Version: 1.1.0
#
# Apps that need to add additional steps or packages can do in the section below.
# -------------------------------------------------------------------------------------
# !!! USE CAUTION WHEN MODIFYING LINES BELOW

# Accepts a desired Nautobot version as build argument, default to 2.0.0
ARG NAUTOBOT_VER

# Accepts a desired Python version as build argument, default to 3.11
ARG PYTHON_VER

# Retrieve published development image of Nautobot base which should include most CI dependencies
FROM ghcr.io/nautobot/nautobot-dev:${NAUTOBOT_VER}-py${PYTHON_VER}

# Runtime argument and environment setup
ARG NAUTOBOT_ROOT=/opt/nautobot

# Devcontainer User Info
ARG USERNAME=vscode
ARG USER_UID=1000
ARG USER_GID=$USER_UID

ENV prometheus_multiproc_dir=/prom_cache
ENV NAUTOBOT_ROOT=${NAUTOBOT_ROOT}
ENV INVOKE_NAUTOBOT_SSOT_UNIFI_LOCAL=true
ENV UV_PROJECT_ENVIRONMENT="/usr/local"
ENV UV_UNMANAGED_INSTALL="/usr/local/bin"

RUN which uv || curl -LsSf https://astral.sh/uv/install.sh | sh
RUN apt-get -y update && apt-get -y install sudo

# !!! USE CAUTION WHEN MODIFYING LINES ABOVE
# -------------------------------------------------------------------------------------
# App-specifc system build/test dependencies.
#
# Example: LDAP requires `libldap2-dev` to be apt-installed before the Python package.
# -------------------------------------------------------------------------------------
# --> Start safe to modify section

# Uncomment the lines below if you are apt-installing any package.
# RUN apt-get -y update && apt-get -y install \
#     libldap2-dev \
#     && rm -rf /var/lib/apt/lists/*

# --> Stop safe to modify section
# -------------------------------------------------------------------------------------
# Install Nautobot App
# -------------------------------------------------------------------------------------
# !!! USE CAUTION WHEN MODIFYING LINES BELOW

# Copy in the source code
WORKDIR /source
COPY . /source

# Get container's installed Nautobot version as a forced constraint
# NAUTOBOT_VER may be a branch name and not a published release therefor we need to get the installed version
#  so pip can use it to recognize local constraints.
RUN python -c 'from importlib.metadata import version; print("nautobot==" + version("nautobot"))' > constraints.txt

# Export the additional development dependencies without replacing the base image's runtime.
RUN uv export --frozen --no-dev --no-emit-project --format requirements-txt --no-hashes --all-extras -o requirements_base.txt
RUN uv export --frozen --no-emit-project --format requirements-txt --no-hashes --all-extras --group dev -o requirements_all.txt
RUN sort requirements_base.txt requirements_all.txt | uniq -u > requirements_dev.txt

RUN --mount=type=cache,target="/root/.cache/uv",sharing=locked \
    uv pip install --system -c constraints.txt -e .[all]
RUN --mount=type=cache,target="/root/.cache/uv",sharing=locked \
    uv pip install --system -c constraints.txt -r requirements_dev.txt

COPY development/nautobot_config.py ${NAUTOBOT_ROOT}/nautobot_config.py
# !!! USE CAUTION WHEN MODIFYING LINES ABOVE

RUN if id "vscode" &>/dev/null; then userdel -r vscode; fi \
    && if id "ubuntu" &>/dev/null; then userdel -r ubuntu; fi

# Create your matching group and user with sudo access
RUN groupadd --gid $USER_GID $USERNAME \
    && useradd --uid $USER_UID --gid $USER_GID -m $USERNAME -s /bin/bash \
    && echo "$USERNAME ALL=(root) NOPASSWD:ALL" > /etc/sudoers.d/$USERNAME \
    && chmod 0440 /etc/sudoers.d/$USERNAME

RUN chown $USER_UID:$USER_GID -R /usr/local
