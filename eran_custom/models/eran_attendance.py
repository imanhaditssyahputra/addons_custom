try:
    from zk import ZK
except ImportError:
    ZK = None
import logging

from numpy import record
from odoo import api, fields, models, tools, _
from odoo.exceptions import ValidationError, UserError
from odoo.tools import DEFAULT_SERVER_DATETIME_FORMAT
import pytz
from datetime import datetime, timedelta, time
_logger = logging.getLogger(__name__)

class EranAttendanceMachineConfig(models.Model):
    _name = 'eran.attendance.machine.config'
    _description = 'Eran Attendance Machine Config'

    name = fields.Char('Nama Mesin')
    ip_address = fields.Char('IP Address', required=True)
    port = fields.Integer('Port', required=True)
    last_sync = fields.Text('Last Sync')
    connection_status = fields.Selection([
        ('online', 'Online'),
        ('offline', 'Offline'),
        ('error', 'Connection Error')
    ], string='Status', default='offline', readonly=True)


    def action_test_connection(self):
        """ Fungsi untuk cek koneksi ke mesin X902 """
        if ZK is None:
            raise UserError(_("Library pyzk (zk) belum terinstall. Install dengan: pip install pyzk"))
        for record in self:
            if not record.ip_address:
                raise UserError(_("Mohon isi IP Address terlebih dahulu!"))
            
            # Inisialisasi koneksi ZK
            zk = ZK(record.ip_address, port=record.port, timeout=5, password=0, force_udp=False, ommit_ping=False)
            conn = None
            try:
                # Coba hubungkan
                conn = zk.connect()
                # Jika berhasil sampai sini, update status
                record.write({
                    'connection_status': 'online',
                    'last_sync': fields.Datetime.now()
                })
                # Opsional: ambil nama mesin dari device
                # device_name = conn.get_device_name()
                
            except Exception as e:
                _logger.error(f"Koneksi Gagal ke {record.ip_address}: {str(e)}")
                record.write({'connection_status': 'error'})
                raise UserError(_("Koneksi Gagal: %s") % str(e))
            finally:
                if conn:
                    conn.disconnect()
        return True
    
    def action_disconnect(self):
        """ Fungsi untuk memutus status koneksi di Odoo """
        for record in self:
            record.write({
                'connection_status': 'offline'
            })
        return True

    def action_reconnect(self):
        """ Fungsi untuk mencoba koneksi ulang ke mesin X902 """
        self.action_test_connection()


    def action_download_data(self):
        
        user_tz = pytz.timezone(self.env.user.tz or 'Asia/Jakarta')
        utc_tz = pytz.utc
        """ Fungsi untuk mendownload data log dari mesin X902 dan simpan ke model log transaksi """
        if ZK is None:
            raise UserError(_("Library pyzk (zk) belum terinstall. Install dengan: pip install pyzk"))
        records = self
        if not records:
            records = self.env['eran.attendance.machine.config'].search([
                ('connection_status', '=', 'online')
            ])
        for record in records:
            if record.connection_status != 'online':
                raise UserError(_("Mesin tidak dalam status online. Mohon tes koneksi terlebih dahulu!"))
            
            zk = ZK(record.ip_address, port=record.port, timeout=10)
            conn = None
            try:
                conn = zk.connect()
                conn.disable_device()
                attendance_logs = conn.get_attendance()
                for log in attendance_logs:
                    machine_time = log.timestamp 
                    local_dt = user_tz.localize(machine_time, is_dst=None)
                    utc_dt_naive = local_dt.astimezone(utc_tz).replace(tzinfo=None)
                    str_utc_time = fields.Datetime.to_string(utc_dt_naive)
                    employee = self.env['hr.employee'].search([('pin', '=', str(log.user_id))], limit=1)

                    existing_log = self.env['eran.attendance.log.transaction'].search([
                            ('user_id', '=', log.user_id),
                            ('timestamp', '=', str_utc_time)
                        ], limit=1)

                    if not existing_log:
                        self.env['eran.attendance.log.transaction'].create({
                            'user_id': log.user_id,
                            'timestamp': str_utc_time,
                            'employee_id': employee.id if employee else False
                        })

                record.write({'last_sync': fields.Datetime.now()})
            except Exception as e:
                raise UserError(("Gagal Mendownload Data: %s") % str(e))
            finally:
                if conn: conn.disconnect()
        return True

  
class eranAttendance(models.Model):
    _inherit = 'hr.attendance'

    # Tambahan field untuk menyimpan info shift (optional)
    date = fields.Date('Tanggal', compute='_compute_date', store=True)
    time_checkin = fields.Char('Jam Masuk', compute='_compute_time_checkin_checkout', store=True)
    time_checkout = fields.Char('Jam Pulang', compute='_compute_time_checkin_checkout', store=True)
    shift_id = fields.Many2one('eran.master.shift', string="Shift")
    overtime_id = fields.Many2one(
        'eran.hr.overtime', 
        string="Overtime", 
        store=True
    )
    checkin_lembur = fields.Datetime('Lembur Dari')
    checkout_lembur = fields.Datetime('Lembur Sampai')
    istirahat_lembur = fields.Integer('Istirahat Lembur (Menit)')
    total_lembur_menit = fields.Integer('Total Lembur (Menit)', compute='_compute_total_lembur', store=True)
    total_lembur_jam = fields.Float('Total Lembur (Jam)', compute='_compute_total_lembur', store=True)

    def float_to_time(self, float_hours):
        if not float_hours:
            return time(0, 0, 0)
        hours, remainder = divmod(float_hours, 1)
        minutes = remainder * 60
        return time(int(hours), int(round(minutes)), 0)

    def cron_sync_attendance_from_log(self):
        """ Fungsi otomatis untuk mencocokkan log mesin berdasarkan tipe jam kerja karyawan """
        _logger.info("=== CRON ATTENDANCE START ===")
        local_tz = pytz.timezone('Asia/Jakarta')
        utc_tz = pytz.utc

        # 1. Ambil log transaksi mesin yang belum diproses
        logs = self.env['eran.attendance.log.transaction'].search([
            ('is_processed', '=', False)
        ], order='timestamp asc')

        _logger.info(
            "Total pending attendance logs: %s",
            len(logs)
        )

        for log in logs:
            # Peta karyawan berdasarkan PIN mesin
            # if log.user_id == 25:
                if not log.employee_id:
                    employee = self.env['hr.employee'].search([('pin', '=', str(log.user_id))], limit=1)
                    if employee:
                        log.write({'employee_id': employee.id})
                    else:
                        continue
                else:
                    employee = log.employee_id

                # Konversi waktu log ke waktu lokal Jakarta
                utc_dt = utc_tz.localize(log.timestamp) #format dari database
                local_dt = utc_dt.astimezone(local_tz)  #format jam indonesia
                local_date = local_dt.date()
                hour_decimal = local_dt.hour + (local_dt.minute / 60.0)
                str_utc_time = fields.Datetime.to_string(log.timestamp)

                # Inisialisasi variabel batas toleransi absen
                start_checkin = None
                end_checkin = None
                start_checkout = None
                end_checkout = None

                # =================================================================
                # JALUR 1: JIKA KARYAWAN FLEXIBLE HOURS -> AMBIL DARI PLANNING.SLOT
                # =================================================================
                if employee.flexible_hours:  # Sesuaikan dengan nama field Boolean Anda di hr.employee
                    start_of_day = local_tz.localize(datetime.combine(local_date, datetime.min.time())).astimezone(utc_tz)
                    end_of_day = local_tz.localize(datetime.combine(local_date, datetime.max.time())).astimezone(utc_tz)

                    # start_date_str = f"{local_date} 00:00:00"
                    # end_date_str = f"{local_date} 23:59:59"
                    # Toleransi mundur ke hari kemarin jika log terjadi dini hari (antisipasi checkout shift malam)
                    # if local_dt.hour < 6:
                    #     local_date = local_date - timedelta(days=1)

                    start_date_str = fields.Datetime.to_string(start_of_day)
                    end_date_str = fields.Datetime.to_string(end_of_day)

                    planning_slot = self.env['planning.slot'].search([
                        ('employee_id', '=', employee.id),
                        ('start_datetime', '<=', start_date_str),
                        ('end_datetime', '>=', start_date_str),
                        ('state', '=', 'published')
                    ], limit=1, order='start_datetime asc')

                    if not planning_slot:
                        planning_slot = self.env['planning.slot'].search([
                                        ('employee_id', '=', employee.id),
                                        ('start_datetime', '<=', local_dt),
                                        ('end_datetime', '>=', local_dt),
                                        ('state', '=', 'published')
                                    ], limit=1, order='start_datetime asc')
                        if not planning_slot:
                            continue

                    shift = planning_slot.shift_id
                    if shift:
                        t_start_checkin = self.float_to_time(shift.start_checkin)
                        t_end_checkin = self.float_to_time(shift.end_checkin)
                        t_start_checkout = self.float_to_time(shift.start_checkout)
                        t_end_checkout = self.float_to_time(shift.end_checkout)

                        # Skenario Keluar: Cek apakah jam selesai < jam mulai (artinya shift malam / lewat tengah malam)
                        if shift.end_time < shift.start_time:
                            # Jika shift malam, tanggal untuk checkout maju 1 hari dari tanggal absen masuk
                            checkout_start_date = local_date - timedelta(days=1)
                            checkout_end_date = local_date + timedelta(days=1)
                            slot_start_checkout = local_tz.localize(datetime.combine(checkout_start_date, t_start_checkout))
                            slot_end_checkout = local_tz.localize(datetime.combine(checkout_end_date, t_end_checkout))
                        else:
                            # Jika shift normal (di hari yang sama), tanggal checkout sama dengan tanggal absen masuk
                            slot_start_checkout = local_tz.localize(datetime.combine(local_date, t_start_checkout))
                            slot_end_checkout = local_tz.localize(datetime.combine(local_date, t_end_checkout))

                        # Menggabungkan tanggal dan waktu lokal ke objek datetime ber-timezone Jakarta
                        start_checkin = local_tz.localize(datetime.combine(local_date, t_start_checkin))
                        end_checkin = local_tz.localize(datetime.combine(local_date, t_end_checkin))
                        start_checkout = slot_start_checkout
                        end_checkout = slot_end_checkout
                    else:
                        continue
                        # 1. Pastikan planning_slot dikonversi ke waktu lokal terlebih dahulu untuk mengambil komponen 'time' yang asli
                        # slot_start_raw = pytz.utc.localize(planning_slot.start_datetime).astimezone(local_tz)
                        # slot_end_raw = pytz.utc.localize(planning_slot.end_datetime).astimezone(local_tz)

                        # # Ekstrak murni jam-menit-detik saja dari modul Planning
                        # time_start_planning = slot_start_raw.time()
                        # time_end_planning = slot_end_raw.time()

                        # # 2. GABUNGKAN: Tanggal diambil dari tanggal log mesin absen (local_date), Jam diambil dari Planning
                        # # Skenario Masuk: Menggunakan tanggal absen saat itu + jam dari planning
                        # slot_start_local = local_tz.localize(datetime.combine(local_date, time_start_planning))
                        # # Jika karyawan absen pulang di pagi hari (misal sebelum jam 09:00 pagi), 
                        # # maka HARI KERJA SEBENARNYA adalah HARI KEMARIN (Tanggal Masuk Shift Malam).
                        # if hour_decimal < 9.0:
                        #     real_work_date = local_dt.date() - timedelta(days=1)
                        # else:
                        #     real_work_date = local_dt.date()

                        # # Skenario Keluar: Cek apakah jam selesai < jam mulai (artinya shift malam / lewat tengah malam)
                        # if time_end_planning < time_start_planning:
                        #     # Jika shift malam, tanggal untuk checkout maju 1 hari dari tanggal absen masuk
                        #     checkout_date = real_work_date + timedelta(days=1)
                        #     slot_end_local = local_tz.localize(datetime.combine(checkout_date, time_end_planning))
                        # else:
                        #     # Jika shift normal (di hari yang sama), tanggal checkout sama dengan tanggal absen masuk
                        #     slot_end_local = local_tz.localize(datetime.combine(real_work_date, time_end_planning))

                        # # Set rentang toleransi (Contoh: 2 jam sebelum & sesudah)
                        # start_checkin = slot_start_local - timedelta(hours=2)
                        # end_checkin = slot_start_local + timedelta(hours=4)
                        # start_checkout = slot_end_local - timedelta(hours=5)
                        # end_checkout = slot_end_local + timedelta(hours=4)

                # =================================================================
                # JALUR 2: JIKA TIDAK FLEXIBLE -> AMBIL DARI shift_id di master employee
                # =================================================================
                else:
                    # Cari kalender kerja aktif dari kontrak karyawan
                    shift = employee.shift_id
                    if shift:
                        # konversi jam shift ke objek time
                        t_start_checkin = self.float_to_time(shift.start_checkin)
                        t_end_checkin = self.float_to_time(shift.end_checkin)
                        t_start_checkout = self.float_to_time(shift.start_checkout)
                        t_end_checkout = self.float_to_time(shift.end_checkout)
                        # Skenario Keluar: Cek apakah jam selesai < jam mulai (artinya shift malam / lewat tengah malam)
                        if shift.end_time < shift.start_time:
                            # Jika shift malam, tanggal untuk checkout maju 1 hari dari tanggal absen masuk
                            checkout_start_date = local_date - timedelta(days=1)
                            checkout_end_date = local_date + timedelta(days=1)
                            slot_start_checkout = local_tz.localize(datetime.combine(checkout_start_date, t_start_checkout))
                            slot_end_checkout = local_tz.localize(datetime.combine(checkout_end_date, t_end_checkout))
                        else:
                            # Jika shift normal (di hari yang sama), tanggal checkout sama dengan tanggal absen masuk
                            slot_start_checkout = local_tz.localize(datetime.combine(local_date, t_start_checkout))
                            slot_end_checkout = local_tz.localize(datetime.combine(local_date, t_end_checkout))

                        # Menggabungkan tanggal dan waktu lokal ke objek datetime ber-timezone Jakarta
                        start_checkin = local_tz.localize(datetime.combine(local_date, t_start_checkin))
                        end_checkin = local_tz.localize(datetime.combine(local_date, t_end_checkin))
                        start_checkout = slot_start_checkout
                        end_checkout = slot_end_checkout
                    else:
                        continue

                    

                # =================================================================
                # EKSEKUSI DATA ABSENSI ODOO (BERLAKU UNTUK KEDUA JALUR)
                # =================================================================
                if start_checkin and end_checkin and start_checkout and end_checkout:
                    
                    # --- LOGIKA PENENTUAN CHECK-IN ---
                    if start_checkin <= local_dt <= end_checkin:
                        day_start_utc = fields.Datetime.to_string(local_tz.localize(datetime.combine(local_date, datetime.min.time())).astimezone(utc_tz))
                        day_end_utc = fields.Datetime.to_string(local_tz.localize(datetime.combine(local_date, datetime.max.time())).astimezone(utc_tz))
                        already_checkin = self.env['hr.attendance'].search([
                            ('employee_id', '=', employee.id),
                            ('check_in', '>=', day_start_utc),
                            ('check_in', '<=', day_end_utc)
                        ], limit=1)

                        if not already_checkin:
                            open_att = self.env['hr.attendance'].search([
                                ('employee_id', '=', employee.id),
                                ('check_out', '=', False)
                            ], limit=1)
                            if open_att:
                                open_att.write({'check_out': open_att.check_in})

                            self.env['hr.attendance'].create({
                                'employee_id': employee.id,
                                'check_in': str_utc_time,
                                'shift_id': shift.id,
                            })
                            log.write({'is_processed': True})
                        else:
                            log.write({'is_processed': True}) # Opsional: tandai log selesai jika diperlukan
                            continue

                    # --- LOGIKA PENENTUAN CHECK-OUT ---
                    elif start_checkout <= local_dt <= end_checkout:
                        open_attendance = self.env['hr.attendance'].search([
                                        ('employee_id', '=', employee.id),
                                        ('check_in', '<', str_utc_time),
                                        '|', 
                                            ('check_out', '=', False), 
                                            ('check_out', '<', str_utc_time)
                                    ], limit=1, order='check_in desc')

                        if open_attendance:
                            open_attendance.write({'check_out': str_utc_time})
                        log.write({'is_processed': True})
                    
                    else:
                        continue

            
        self.env.cr.flush()
        _logger.info("=== CRON ATTENDANCE FINISHED ===")
        return True

    @api.depends('check_in')
    def _compute_date(self):
        for rec in self:
            if rec.check_in:
                # Mengambil timezone dari user/context, jika kosong otomatis pakai Asia/Jakarta
                tz_name = rec.env.context.get('tz') or rec.env.user.tz or 'Asia/Jakarta'
                local_tz = pytz.timezone(tz_name)
                local_dt = pytz.UTC.localize(rec.check_in).astimezone(local_tz)
                rec.date = local_dt.date()
            else:
                rec.date = False

    @api.depends('checkin_lembur', 'checkout_lembur', 'istirahat_lembur')
    def _compute_total_lembur(self):
        for rec in self:
            if rec.checkin_lembur and rec.checkout_lembur:
                total_seconds = (rec.checkout_lembur - rec.checkin_lembur).total_seconds()
                total_menit_kotor = total_seconds / 60.0
                total_menit_bersih = total_menit_kotor - rec.istirahat_lembur
                rec.total_lembur_menit = max(int(total_menit_bersih), 0)
                rec.total_lembur_jam = rec.total_lembur_menit / 60
            else:
                rec.total_lembur_menit = 0
                rec.total_lembur_jam = 0.0
  
    @api.depends('check_in', 'check_out')
    def _compute_time_checkin_checkout(self):
        local_tz = pytz.timezone('Asia/Jakarta')
        for rec in self:
            if rec.check_in:
                # Ubah timezone dari UTC ke Asia/Jakarta
                local_checkin = pytz.utc.localize(rec.check_in).astimezone(local_tz)
                rec.time_checkin = local_checkin.strftime('%H:%M')
            else:
                rec.time_checkin = False

            if rec.check_out:
                # Ubah timezone dari UTC ke Asia/Jakarta
                local_checkout = pytz.utc.localize(rec.check_out).astimezone(local_tz)
                rec.time_checkout = local_checkout.strftime('%H:%M')
            else:
                rec.time_checkout = False

class eranAttendanceLog(models.Model):
    _name = 'eran.attendance.log.transaction'
    _description = 'Log Transaksi Absen Mesin'
    _order = 'timestamp desc' # Agar data terbaru muncul di atas

    user_id = fields.Integer('User ID mesin')
    employee_id = fields.Many2one('hr.employee', string="employee")
    timestamp = fields.Datetime('Timestamp')
    is_processed = fields.Boolean(string="Processed", default=False)

    collector_key = fields.Char(
        string="Collector Key",
        copy=False,
        index=True
    )

    _sql_constraints = [
        (
            'collector_key_unique',
            'unique(collector_key)',
            'Attendance log dari collector tidak boleh duplikat!'
        )
    ]

class eranplanningSlot(models.Model):
    _inherit = 'planning.slot'

    # Tambahan field untuk menyimpan info shift (optional)
    shift_id = fields.Many2one('eran.master.shift', string="Shift", store=True)
    actual_start = fields.Datetime('Actual Start', readonly=True, compute='_compute_actual_times', store=True)
    actual_end = fields.Datetime('Actual End', readonly=True, compute='_compute_actual_times', store=True)

    @api.depends('start_datetime', 'end_datetime')
    def _compute_actual_times(self):
        local_tz = pytz.timezone('Asia/Jakarta')
        utc_tz = pytz.utc

        for slot in self:
            if slot.start_datetime and slot.end_datetime:
                # Konversi waktu dari UTC ke Waktu Lokal Jakarta
                utc_start = utc_tz.localize(slot.start_datetime)
                utc_end = utc_tz.localize(slot.end_datetime)
                local_start = utc_start.astimezone(local_tz)
                local_end = utc_end.astimezone(local_tz)

                slot.actual_start = slot.start_datetime
                slot.actual_end = slot.end_datetime

                # Ekstrak murni jam-menit-detik saja dari modul Planning
                time_start_planning = local_start.hour + (local_start.minute / 60.0)
                time_end_planning = local_end.hour + (local_end.minute / 60.0)

                shift = self.env['eran.master.shift'].search([('start_time', '=', time_start_planning), ('end_time', '=', time_end_planning)], limit=1)
                slot.shift_id = shift.id if shift else False

    @api.onchange('shift_id')
    def _onchange_shift_or_date(self):
        for rec in self:

            if not rec.shift_id or not rec.start_datetime:
                continue

            # Ambil timezone user
            tz_name = (
                self.env.context.get('tz')
                or self.env.user.tz
                or 'UTC'
            )

            user_tz = pytz.timezone(tz_name)

            # Datetime Odoo disimpan dalam UTC
            start_utc = fields.Datetime.to_datetime(
                rec.start_datetime
            )

            if start_utc.tzinfo is None:
                start_utc = pytz.UTC.localize(start_utc)

            # Konversi ke timezone user
            start_local = start_utc.astimezone(user_tz)

            # Ambil tanggal pilihan user
            selected_date = start_local.date()

            # Ambil jam dari Master Shift
            start_hour = float(rec.shift_id.start_time)
            end_hour = float(rec.shift_id.end_time)

            # Bentuk datetime lokal
            base_datetime = datetime.combine(
                selected_date,
                time.min
            )

            local_start = (
                base_datetime + timedelta(hours=start_hour)
            )

            local_end = (
                base_datetime + timedelta(hours=end_hour)
            )

            # Jika shift melewati tengah malam
            if local_end <= local_start:
                local_end += timedelta(days=1)

            # Localize sesuai timezone user
            local_start = user_tz.localize(local_start)
            local_end = user_tz.localize(local_end)

            # Konversi kembali ke UTC untuk Odoo
            utc_start = local_start.astimezone(
                pytz.UTC
            ).replace(tzinfo=None)

            utc_end = local_end.astimezone(
                pytz.UTC
            ).replace(tzinfo=None)

            # Isi Planning Slot
            rec.start_datetime = utc_start
            rec.end_datetime = utc_end

class eranAttendanceOvertime(models.Model):
    _name = 'eran.hr.overtime'
    _description = 'attendance overtime'
    _order = 'tanggal_pengajuan desc' # Agar data terbaru muncul di atas
    _inherit = ['mail.thread', 'mail.activity.mixin'] 

    STATE_SELECTION = [
        ('draft', 'Draft'),
        ('waiting_approval', 'Waiting Approval'),
        ('approved', 'Approved'),
        ('done', 'Done'),
        ('closed', 'Closed')
    ]
    name = fields.Char('Nama Document', default='New')
    tanggal_pengajuan = fields.Date('Tanggal Pengajuan')
    state = fields.Selection(STATE_SELECTION, string='State', default='draft', tracking=True)
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)

    # APPROVAL 
    approval_line_ids = fields.One2many('eran.attendance.overtime.approval.line', 'overtime_id', string="Approval Line", )
    approval_attendance_overtime_id = fields.Many2one('mans.approval.hr', string="Approval HR", compute="_compute_approval_attendance_overtime_id")
    approval_rule = fields.Selection(related="approval_attendance_overtime_id.approval_rule", string="Approval Rule")
    approval_type = fields.Selection(related="approval_attendance_overtime_id.approval_type", string="Approval Type")
    models = fields.Selection(related="approval_attendance_overtime_id.models", string="Model")
    assigned_to_ids = fields.Many2many(comodel_name="res.users",string="Approver",)
    user_in_assigned_to = fields.Boolean(string="User Is Assigned", compute="_computed_user_in_assigned_to")

    # Attendance Overtime Line
    attendance_overtime_line = fields.One2many('eran.hr.overtime.line', 'overtime_id', 'Attendance Overtime Line', copy=True)

    def btn_draft(self):
        self.state = 'draft'

    def btn_waiting_approval(self):
        # set approver
        records = []
        is_sunday = False
        if self.tanggal_pengajuan:
            date = fields.Date.from_string(self.tanggal_pengajuan)
            is_sunday = date.weekday() == 6
        if self.env.user.sudo().employee_id.approver_ids:
            for appr_line in self.approval_attendance_overtime_id:
                if appr_line.approval_type == 'position-base-approval':
                    for job in appr_line.job_ids:
                        for approver in self.env.user.sudo().employee_id.approver_ids:
                            if job.job_id.id == approver.job_id.id:
                                records.append(approver.user_id.id)
                                if is_sunday:
                                    self.env['eran.attendance.overtime.approval.line'].create({
                                        'overtime_id': self.id,
                                        'user_id': approver.user_id.id,
                                    })
                                else:
                                    president_director = job.job_id.name == 'PRESIDEN DIRECTOR'
                                    if not president_director:
                                        self.env['eran.attendance.overtime.approval.line'].create({
                                            'overtime_id': self.id,
                                            'user_id': approver.user_id.id,
                                        })

                else:
                    for user in appr_line.user_ids:
                        records.append(user.user_id.id)
                        self.env['eran.attendance.overtime.approval.line'].create({
                                'overtime_id': self.id,
                                'user_id': user.user_id.id,
                            })
        
        if not self.env.user.sudo().employee_id.approver_ids or len(records) == 0:
            raise ValidationError(_("Can't find approver for current user!"))

        self.assigned_to_ids = [(6, 0, records)]
        activity_type_id = self.env.ref("mail.mail_activity_data_todo").id
        res_model_id = self.env['ir.model'].sudo().search([('model', '=', 'eran.hr.overtime')], limit=1).id

        # send notification 
        if self.approval_rule == 'only-one-approved':
            # send notification to the first approver
            for rec in records:
                self.send_mail_activity(activity_type_id, rec, self.id, res_model_id)
        else:
            # send notification to all approver
            self.send_mail_activity(activity_type_id, records[0], self.id, res_model_id)

        # set state
        self.write({'state':'waiting_approval'})
    
    def send_mail_activity(self, activity_type_id, user_id, res_id, res_model_id):
        self.env["mail.activity"].sudo().create(
            {
                "activity_type_id": activity_type_id,
                "note": _(
                    "You have employees in the Attendance Overtime document that you need to approve "
                    "Check if an action is needed."
                ),
                "user_id": (
                    user_id
                ),
                "res_id": res_id,
                "res_model_id": res_model_id,
                'summary': 'Reminder Attendance Overtime Approval',
            }
        )

    def btn_approved(self):
        # set approval
        approval_attendance_overtimen = self.env['eran.attendance.overtime.approval.line']
        # set is approved
        record = approval_attendance_overtimen.search([('overtime_id', '=', self.id), ('user_id', '=', self.env.user.id),('is_approved', '=', False)], limit=1)
        record.write({'is_approved': True, 'date_approved': datetime.now()})
        
        res_model_id = self.env['ir.model'].sudo().search([('model', '=', 'eran.hr.overtime')], limit=1).id

        # set state
        if self.approval_rule == 'only-one-approved':
            # self.active_approver = self.assigned_to_ids
            if any(self.approval_line_ids.mapped('is_approved')):
                self.write({'state':'approved'})
                # set all mail activity to be done
                self.env["mail.activity"].sudo().search([('res_id', '=', self.id), ('res_model_id', '=', res_model_id)]).action_done()
                # self._compute_to_attendance()
        # set state
        else:
            is_approved_counted = len(approval_attendance_overtimen.search([('is_approved', '=', True), ('overtime_id.models', '=', 'overtime'), ('overtime_id', '=', self.id)]).ids)
            approval_attendance_overtimen_user = [rec.user_id for rec in approval_attendance_overtimen.search([], order='id asc')]
            current_user_id = approval_attendance_overtimen_user[is_approved_counted - 1] if is_approved_counted else approval_attendance_overtimen_user[0]

            if all(self.approval_line_ids.mapped('is_approved')):
                self.write({'state':'approved'})
                self.env["mail.activity"].sudo().search([('res_id', '=', self.id),('res_model_id', '=', res_model_id),('user_id', '=', current_user_id.id)]).action_done()
                # self._compute_to_attendance()
            else:
                # assign to the next approver
                user_id = approval_attendance_overtimen_user[is_approved_counted]

                # set mail activity to be done one by one
                self.env["mail.activity"].sudo().search([('res_id', '=', self.id),('res_model_id', '=', res_model_id),('user_id', '=', current_user_id.id)]).action_done()
                activity_type_id = self.env.ref("mail.mail_activity_data_todo").id
                
                # send notification to the next approver
                self.send_mail_activity(activity_type_id, user_id.id, self.id, res_model_id)
    
    def btn_set_to_draft(self):
        # ulink mail activity
        res_model_id = self.env['ir.model'].sudo().search([('model', '=', 'eran.hr.overtime')], limit=1).id
        self.env["mail.activity"].sudo().search([('res_id', '=', self.id), ('res_model_id', '=', res_model_id)]).unlink()
        # reset assigned_to_ids
        self.assigned_to_ids = [(6, 0, [])]
        # reset approval line
        self.env['eran.attendance.overtime.approval.line'].search([('overtime_id', '=', self.id)]).unlink()
        # set state
        self.write({'state':'draft'})

    def btn_done(self):
        self._compute_to_attendance()


    def _compute_approval_attendance_overtime_id(self):
        for rec in self:
            rec.approval_attendance_overtime_id = self.env['mans.approval.hr'].search([('models', '=', 'attendance_overtime')], limit=1).id

    def _computed_user_in_assigned_to(self):
        if self.assigned_to_ids and self.state == 'waiting_approval':
            if self.approval_rule == 'only-one-approved':
                self.user_in_assigned_to = True if self.env.user.id in self.assigned_to_ids.ids else False
            else:
                for appr in self.approval_line_ids:
                    if appr.is_approved:
                        continue
                    else:
                        self.user_in_assigned_to = True if self.env.user.id == appr.user_id.id else False
                        break
        else:
            self.user_in_assigned_to = False

    def _compute_to_attendance(self):
        for rec in self:
            if rec.state == 'approved' and rec.attendance_overtime_line:
                
                # Ambil timezone dari user yang sedang login (default ke Asia/Jakarta jika tidak diatur)
                user_tz = pytz.timezone(self.env.user.tz or 'Asia/Jakarta')
                
                for line in rec.attendance_overtime_line:
                    # Validasi kelengkapan data sebelum diproses
                    if not line.tanggal_pengajuan or not line.start_actual or not line.finish_actual:
                        continue

                    # 1. Tentukan rentang waktu lokal (awal & akhir hari berdasarkan tanggal pengajuan)
                    local_start = datetime.combine(line.tanggal_pengajuan, time.min) # 00:00:00
                    local_end = datetime.combine(line.tanggal_pengajuan, time.max)   # 23:59:59

                    # 2. Lokalisasikan ke timezone user, lalu konversi ke UTC untuk query database
                    utc_start = user_tz.localize(local_start).astimezone(pytz.utc).strftime(DEFAULT_SERVER_DATETIME_FORMAT)
                    utc_end = user_tz.localize(local_end).astimezone(pytz.utc).strftime(DEFAULT_SERVER_DATETIME_FORMAT)

                    # 3. Cari menggunakan ORM Odoo (Lebih aman dan otomatis mendukung lintas user/timezone)
                    attendance_date = self.env['hr.attendance'].search([
                        ('employee_id', '=', line.employee_id.id),
                        ('check_in', '>=', utc_start),
                        ('check_in', '<=', utc_end)
                    ], limit=1)

                    # 4. Jika record absensi ditemukan, lakukan pembaruan data
                    if attendance_date:
                        # Konversi jam float ke format jam dan menit
                        start_hours, start_minutes = divmod(line.start_actual * 60, 60)
                        finish_hours, finish_minutes = divmod(line.finish_actual * 60, 60)

                        # Buat objek datetime lokal sesuai input user (WIB)
                        local_checkin = datetime.combine(line.tanggal_pengajuan, time.min) + timedelta(hours=int(start_hours), minutes=int(start_minutes))
                        local_checkout = datetime.combine(line.tanggal_pengajuan, time.min) + timedelta(hours=int(finish_hours), minutes=int(finish_minutes))

                        if line.finish_actual < line.start_actual:
                            local_checkout += timedelta(days=1)

                        dt_checkin_utc = user_tz.localize(local_checkin).astimezone(pytz.utc)
                        dt_checkout_utc = user_tz.localize(local_checkout).astimezone(pytz.utc)

                        # Tulis data lembur ke record absensi yang ditemukan
                        attendance_date.write({
                            'overtime_id': rec.id,
                            'checkin_lembur': dt_checkin_utc.strftime(DEFAULT_SERVER_DATETIME_FORMAT),
                            'checkout_lembur': dt_checkout_utc.strftime(DEFAULT_SERVER_DATETIME_FORMAT),
                            'istirahat_lembur': line.istirahat_actual,
                            'total_lembur_menit': line.durasi_actual,
                            'total_lembur_jam': line.durasi_actual / 60
                        })
                        self.write({'state':'closed'})
                    else:
                        # Jika absensi tidak ditemukan, munculkan pesan eror beserta nama karyawan
                        raise ValidationError(_("Gagal mengirim data! Absensi untuk %s pada tanggal %s tidak ditemukan.") % (line.employee_id.name, line.tanggal_pengajuan))
            else:
                raise ValidationError(_("Gagal memproses! Status lembur belum selesai ('approved') atau baris lembur kosong."))

class EranAttendanceOvertimeApprovalLine(models.Model):
    _name = 'eran.attendance.overtime.approval.line'
    _description = 'Attendance Overtime Approval Line'

    overtime_id = fields.Many2one('eran.hr.overtime', string='Overtime', ondelete='cascade')
    is_approved = fields.Boolean(string="Is Approved")
    date_approved = fields.Datetime(string="Date Approved")
    user_id = fields.Many2one('res.users', string="User")    
    signature = fields.Binary(related='user_id.employee_id.signature', string="Signature")

class eranAttendanceOvertimeLine(models.Model):
    _name = 'eran.hr.overtime.line'
    _description = 'attendance overtime line'

    overtime_id = fields.Many2one('eran.hr.overtime', "overtime",
        required=True, ondelete='cascade', index=True, copy=False)
    employee_id = fields.Many2one('hr.employee', string="Employee")
    start_plan = fields.Float('Start Plan')
    finish_plan = fields.Float('Finish Plan')
    istirahat_plan = fields.Integer('Istirahat Plan (Menit)')
    durasi_plan = fields.Integer('Durasi Plan (Menit)', compute='_compute_durasi_plan')
    start_actual = fields.Float('Start Actual')
    finish_actual = fields.Float('Finish Actual')
    istirahat_actual = fields.Integer('Istirahat Actual (Menit)')
    durasi_actual = fields.Integer('Durasi Actual (Menit)', compute='_compute_durasi_actual')
    tanggal_pengajuan = fields.Date(
        related='overtime_id.tanggal_pengajuan', 
        string='Tanggal Pengajuan', 
        store=True, 
        index=True)

    company_id = fields.Many2one(
        related='overtime_id.company_id',
        store=True, index=True, precompute=True)
    

    @api.depends('start_plan', 'finish_plan', 'istirahat_plan')
    def _compute_durasi_plan(self):
        for rec in self:
            if rec.start_plan and rec.finish_plan:
                # 1. Hitung total jam kerja (hasilnya dalam satuan JAM, misal 8.5)
                total_jam = rec.finish_plan - rec.start_plan
                
                # 2. Ubah total jam tersebut menjadi MENIT (misal 8.5 * 60 = 510 menit)
                total_menit = total_jam * 60
                
                # 3. Kurangi langsung dengan istirahat_plan yang sudah berformat MENIT
                durasi_bersih_menit = total_menit - rec.istirahat_plan
                
                # 4. Masukkan ke durasi_plan (gunakan max agar tidak bernilai minus jika input salah)
                rec.durasi_plan = max(int(durasi_bersih_menit), 0)
            else:
                rec.durasi_plan = 0


    @api.depends('start_actual', 'finish_actual', 'istirahat_actual')
    def _compute_durasi_actual(self):
        for rec in self:
            if rec.start_actual and rec.finish_actual:
                # 1. Hitung total jam kerja (hasilnya dalam satuan JAM, misal 8.5)
                total_jam = rec.finish_actual - rec.start_actual
                
                # 2. Ubah total jam tersebut menjadi MENIT (misal 8.5 * 60 = 510 menit)
                total_menit = total_jam * 60
                
                # 3. Kurangi langsung dengan istirahat_actual yang sudah berformat MENIT
                durasi_bersih_menit = total_menit - rec.istirahat_actual
                
                # 4. Masukkan ke durasi_actual (gunakan max agar tidak bernilai minus jika input salah)
                rec.durasi_actual = max(int(durasi_bersih_menit), 0)
            else:
                rec.durasi_actual = 0

class eranReportDailyAttendance(models.Model):
    _name = 'eran.report.daily.attendance'
    _description = 'Daily Attendance Report'

    employee_id = fields.Many2one('hr.employee', string="Employee")
    tanggal = fields.Date(string="Tanggal")
    check_in = fields.Datetime(string="Check In")
    check_out = fields.Datetime(string="Check Out")
    
