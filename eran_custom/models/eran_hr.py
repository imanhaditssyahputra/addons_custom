# Part of Odoo. See LICENSE file for full copyright and licensing details.

from collections import defaultdict

from odoo import models, fields
from odoo.tools import populate
from datetime import datetime, timedelta, time

class HrDepartment(models.Model):
    _inherit = 'hr.department'

    code = fields.Char('Code')


class HrEmployee(models.Model):
    _inherit = 'hr.employee'

    shift_id = fields.Many2one("eran.master.shift",
        string="Shift",
        help="Master data shift employee module",
        domain="")

    certificate = fields.Selection(
        selection=[
            ('smp', 'SMP'),
            ('graduate', 'SMK/SMA'),
            ('diploma', 'Diploma'),
            ('bachelor', 'Sarjana'),
            ('master', 'Master'),
            ('doctor', 'Doctor'),
            ('other', 'Other'),
        ],
        string='certificate',
        default='graduate',
        required=True,
    )

    hire_date = fields.Date(string='Hire Date', required=True, default=fields.Date.context_today)

    
class HrContract(models.Model):
    _inherit = 'hr.contract'

    def _generate_work_entries(self, date_start, date_end, *args, **kwargs):
        # 1. Cek jika date_start berupa objek date biasa, konversi ke datetime (jam 00:00:00)
        if date_start and not isinstance(date_start, datetime):
            if hasattr(date_start, 'strftime'): # Memastikan ini objek date
                date_start = datetime.combine(date_start, time.min)
            else:
                # Jika string, konversi ke datetime object
                date_start = fields.Datetime.from_string(date_start)

        # 2. Cek jika date_end berupa objek date biasa, konversi ke datetime (jam 23:59:59)
        if date_end and not isinstance(date_end, datetime):
            if hasattr(date_end, 'strftime'):
                date_end = datetime.combine(date_end, time.max)
            else:
                date_end = fields.Datetime.from_string(date_end)

        # 3. Jalankan fungsi asli bawaan Odoo dengan parameter yang sudah aman
        return super(HrContract, self)._generate_work_entries(date_start, date_end, *args, **kwargs)

    def reminder_abiskontrak(self):
        # Ambil tanggal hari ini
        today = fields.Date.today()

        # Cari kontrak yang akan berakhir dalam 30 hari ke depan
        contracts = self.search([
            ('date_end', '>=', today),
            ('date_end', '<=', today + timedelta(days=30)),
            ('state', '=', 'open')  # Hanya kontrak yang aktif
        ])

        for contract in contracts:
            employee = contract.employee_id
            # Ambil user HR Responsible di kontrak, jika kosong fallback ke user saat ini
            hr_user = contract.hr_responsible_id or self.env.user
            
            if employee and hr_user:
                contract.activity_schedule(
                    'mail.mail_activity_data_todo',
                    date_deadline=contract.date_end,
                    summary=f'Reminder Kontrak Habis: {employee.name}',
                    note=f'Kontrak karyawan <b>{employee.name}</b> akan berakhir pada <b>{contract.date_end}</b>. Harap lakukan evaluasi atau perpanjangan kontrak.',
                    user_id=hr_user.id
                )
                
class HrEmployeeBase(models.AbstractModel):
    _inherit = "hr.employee.base"
    _description = "Basic Employee"
    _order = 'name'

    employee_type = fields.Selection(
        selection_add=[('oursourcing', 'Oursourcing')],
        ondelete={'oursourcing': 'set default'}
    )