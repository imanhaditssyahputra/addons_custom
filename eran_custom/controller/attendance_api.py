
import json
import hmac

from odoo import http, fields
from odoo.http import request, Response


class EranAttendanceAPI(http.Controller):

    @http.route(
        '/api/eran/attendance/sync',
        type='http',
        auth='public',
        methods=['POST'],
        csrf=False
    )
    def sync_attendance(self, **kwargs):

        try:
            # =====================================
            # 1. VALIDASI API KEY
            # =====================================

            api_key = request.env[
                'ir.config_parameter'
            ].sudo().get_param(
                'eran_custom.attendance_api_key'
            )

            authorization = request.httprequest.headers.get(
                'Authorization', ''
            )

            token = ''

            if authorization.startswith('Bearer '):
                token = authorization[7:]

            if not api_key or not hmac.compare_digest(
                token,
                api_key
            ):
                return self._response({
                    'success': False,
                    'message': 'Unauthorized'
                }, 401)

            # =====================================
            # 2. AMBIL DATA JSON
            # =====================================

            data = request.httprequest.get_json(silent=True) or {}

            logs = data.get('logs', [])

            if not isinstance(logs, list):
                return self._response({
                    'success': False,
                    'message': 'Format logs tidak valid'
                }, 400)

            if len(logs) > 500:
                return self._response({
                    'success': False,
                    'message': 'Maksimal 500 log per request'
                }, 400)

            # =====================================
            # 3. MODEL ODOO
            # =====================================

            AttendanceLog = request.env[
                'eran.attendance.log.transaction'
            ].sudo()

            Employee = request.env[
                'hr.employee'
            ].sudo()

            created = 0
            duplicated = 0
            employee_not_found = 0

            # =====================================
            # 4. PROSES SETIAP LOG
            # =====================================

            for log in logs:

                if not isinstance(log, dict):
                    return self._response({
                        'success': False,
                        'message': 'Format salah: setiap log harus berupa object'
                    }, 400)

                collector_key = log.get('event_key')
                user_id = log.get('user_id')
                timestamp = log.get('timestamp')

                if (
                    not collector_key
                    or user_id is None
                    or not timestamp
                ):
                    return self._response({
                        'success': False,
                        'message': 'event_key, user_id, dan timestamp wajib diisi'
                    }, 400)

                try:
                    user_id = int(user_id)
                    timestamp = fields.Datetime.to_string(
                        fields.Datetime.to_datetime(timestamp)
                    )
                except (ValueError, TypeError):
                    return self._response({
                        'success': False,
                        'message': 'Format user_id atau timestamp tidak valid'
                    }, 400)

                # =================================
                # 5. CEK DUPLIKASI
                # =================================

                existing = AttendanceLog.search([
                    ('collector_key', '=', collector_key)
                ], limit=1)

                # Cek juga transaksi lama berdasarkan user_id + timestamp
                if not existing:
                    existing = AttendanceLog.search([
                        ('user_id', '=', user_id),
                        ('timestamp', '=', timestamp)
                    ], limit=1)

                if existing:
                    # Tandai transaksi lama dengan collector_key
                    if not existing.collector_key:
                        existing.write({
                            'collector_key': collector_key
                        })

                if existing:
                    duplicated += 1
                    continue

                # =================================
                # 6. MAPPING USER ID KE EMPLOYEE PIN
                # =================================

                employee = Employee.search([
                    ('pin', '=', str(user_id))
                ], limit=1)

                if not employee:
                    employee_not_found += 1

                # =================================
                # 7. CREATE TRANSACTION
                # =================================

                AttendanceLog.create({
                    'collector_key': collector_key,
                    'user_id': user_id,
                    'timestamp': timestamp,
                    'employee_id': employee.id if employee else False,
                })

                created += 1

            # =====================================
            # 8. RESPONSE
            # =====================================

            return self._response({
                'success': True,
                'created': created,
                'duplicated': duplicated,
                'employee_not_found': employee_not_found,
                'total_received': len(logs),
            })

        except Exception as e:

            return self._response({
                'success': False,
                'message': str(e)
            }, 500)

    def _response(self, data, status=200):

        return Response(
            json.dumps(data),
            status=status,
            content_type='application/json'
        )
