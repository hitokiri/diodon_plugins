FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends curl ca-certificates \
 && rm -rf /var/lib/apt/lists/*

RUN python3 -m venv /opt/semgrep \
 && /opt/semgrep/bin/pip install --no-cache-dir semgrep==1.190.0

ENV PATH="/opt/semgrep/bin:${PATH}"

RUN curl -sSL "https://github.com/google/osv-scanner/releases/download/v2.8.1/osv-scanner_linux_amd64" -o /usr/local/bin/osv-scanner \
 && chmod +x /usr/local/bin/osv-scanner \
 && osv-scanner --version

WORKDIR /workspace

COPY run-checks.sh /usr/local/bin/security-check
RUN chmod +x /usr/local/bin/security-check

# usuario sin privilegios (SonarQube docker:S6471: la imagen no debe
# correr como root; el escaneo solo necesita lectura del workspace)
RUN groupadd -g 1000 scanner && useradd -u 1000 -g 1000 -m -s /usr/sbin/nologin scanner

USER scanner

ENTRYPOINT ["security-check"]