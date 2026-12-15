FROM python:3.10-slim-bookworm
ARG DEBIAN_FRONTEND=noninteractive
ARG REQUIREMENTS_FILE=production.txt
ARG DJANGO_SETTINGS_MODULE=config.settings.production

RUN apt-get update -qq -y \
    && apt-get install -y curl wget python3 python3-dev python3-pip git \
    libgeos-dev libcurl4-gnutls-dev librtmp-dev python3-gdal libyaml-dev \
    locales nginx supervisor postgresql-client libpq-dev \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/* /tmp/* /var/tmp/*

# Requirements have to be pulled and installed here, otherwise caching won't work
COPY ./requirements /requirements
RUN pip install -r /requirements/$REQUIREMENTS_FILE

COPY . /app
RUN useradd django
RUN chown -R django:django /app
WORKDIR /app

# EDATOS-5941: collectstatic runs as root; staticfiles goes to django because the named volume is seeded
# from here (ownership included) and edatos-start.sh refreshes it as django with `collectstatic --clear`.
RUN python manage.py collectstatic --noinput && chown -R django:django /app/staticfiles

COPY ./compose/django/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

# EDATOS-5941: common-metadata resolver (inert without the Swarm bootstrap file); psycopg2 and
# cryptography already come with the requirements. See the meta-repo CLAUDE.md, "Deployment (Swarm)".
COPY --from=edatoscfg __init__.py deploy_env.py with-config.sh /opt/edatos-config/config/
COPY --from=edatoslib *.py /opt/edatos-config/edatos_config/
RUN sed -i 's/\r$//' /opt/edatos-config/config/with-config.sh /app/compose/django/edatos-start.sh \
    && chmod 755 /opt/edatos-config/config/with-config.sh /app/compose/django/edatos-start.sh
ENV EDATOS_CONFIG_TARGET=osmcha-api \
    EDATOS_CONFIG_PYTHON=python

USER django
VOLUME /app/staticfiles

# Default number of gunicorn worker processes. Using an env var instead of --workers
# in the command below lets users of this docker image override the default easily.
ENV WEB_CONCURRENCY 4

ENTRYPOINT ["/entrypoint.sh"]
CMD ["gunicorn", "config.wsgi", "-t", "120", "-b", "0.0.0.0:5000", "--access-logfile", "-"]
