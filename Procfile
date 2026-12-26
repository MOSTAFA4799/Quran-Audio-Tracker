web: gunicorn config.wsgi --timeout 300 --log-file -
release: python manage.py migrate --noinput && python manage.py collectstatic --noinput
