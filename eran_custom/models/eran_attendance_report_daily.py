from odoo import models, fields, tools


class eranAttendanceReportDailyView(models.Model):
    _name = "eran.attendance.report.daily.view"
    _description = "Detail Report Attendance Harian"
    _auto = False
    _order = "date DESC, department_id, employee_id"

    id = fields.Integer(readonly=True)

    employee_id = fields.Many2one("hr.employee", string="Karyawan", readonly=True)
    department_id = fields.Many2one("hr.department", string="Departemen", readonly=True)
    employee_type = fields.Selection(
        selection=[
            ("employee", "Employee"),
            ("oursourcing", "Oursourcing"),
            ("student", "Student"),
            ("trainee", "Trainee"),
            ("freelance", "Freelancer"),
        ],
        string="Employee Type",
        readonly=True
    )
    date = fields.Date(string="Tanggal", readonly=True)
    shift_id = fields.Many2one("eran.master.shift", string="Shift", readonly=True)
    jenis_hari = fields.Selection([
        ("hkb", "Hari Kerja Biasa"),
        ("hks", "Hari Kerja Sabtu"),
        ("hkm", "Hari Minggu"),
    ], string="Jenis Hari", readonly=True)
    jadwal_masuk = fields.Float(string="Jadwal Masuk", readonly=True)
    jadwal_keluar = fields.Float(string="Jadwal Keluar", readonly=True)
    actual_checkin = fields.Char(string="Aktual Masuk", readonly=True)
    actual_checkout = fields.Char(string="Aktual Pulang", readonly=True)
    total_jam_kerja = fields.Float(string="Total Jam Kerja",readonly=True)
    terlambat_menit = fields.Float(string="Terlambat (Menit)", readonly=True)
    terlambat_jam = fields.Float(string="Terlambat (Jam)", readonly=True)
    frekuensi_terlambat = fields.Integer(string="Frekuensi Terlambat", readonly=True)
    status_absen = fields.Selection([
        ("hadir", "Hadir"),
        ("alfa", "Alfa"),
        ("izin", "Izin"),
        ("sakit", "Sakit"),
        ("cuti", "Cuti"),
        ("non_aktif", "Non Aktif"),
        ("libur", "Libur"),
    ], string="Status Absensi", readonly=True)
    total_lembur_jam = fields.Float(string="Total Lembur (Jam)", readonly=True)
    total_lembur_menit = fields.Integer(string="Total Lembur (Menit)", readonly=True)

    def init(self):
        tools.drop_view_if_exists(
            self.env.cr,
            self._table
        )

        self.env.cr.execute(f"""
            CREATE OR REPLACE VIEW {self._table} AS (
                WITH RECURSIVE

                -- =================================================
                -- 1. KALENDER KARYAWAN NON FLEXIBLE
                -- =================================================
                non_flexible_calendar AS (
                    SELECT
                        e.id AS employee_id,
                        gs.tanggal::date AS tanggal
                    FROM hr_employee e

                    LEFT JOIN resource_resource rr
                        ON rr.id = e.resource_id

                    JOIN LATERAL (
                        SELECT
                            MIN(c.date_start) AS tanggal_mulai
                        FROM hr_contract c
                        WHERE c.employee_id = e.id
                        AND c.state IN ('open', 'close')
                    ) contract_start ON TRUE

                    JOIN LATERAL generate_series(
                        contract_start.tanggal_mulai::timestamp,
                        CURRENT_DATE::timestamp,
                        INTERVAL '1 day'
                    ) gs(tanggal) ON TRUE

                    WHERE COALESCE(rr.flexible_hours, FALSE) = FALSE
                    AND contract_start.tanggal_mulai IS NOT NULL

                    -- Senin sampai Sabtu
                    AND EXTRACT(ISODOW FROM gs.tanggal) BETWEEN 1 AND 6
                ),

                -- =================================================
                -- 2. KALENDER KARYAWAN FLEXIBLE
                -- Hanya tanggal yang mempunyai planning slot
                -- =================================================
                flexible_calendar AS (
                    SELECT DISTINCT
                        ps.employee_id,
                        gs.tanggal::date AS tanggal
                    FROM planning_slot ps

                    JOIN hr_employee e
                        ON e.id = ps.employee_id

                    LEFT JOIN resource_resource rr
                        ON rr.id = e.resource_id

                    JOIN LATERAL generate_series(
                        (
                            ps.start_datetime AT TIME ZONE 'UTC'
                            AT TIME ZONE 'Asia/Jakarta'
                        )::date::timestamp,
                        (
                            ps.end_datetime AT TIME ZONE 'UTC'
                            AT TIME ZONE 'Asia/Jakarta'
                        )::date::timestamp,
                        INTERVAL '1 day'
                    ) gs(tanggal) ON TRUE

                    WHERE COALESCE(rr.flexible_hours, FALSE) = TRUE
                    AND ps.state = 'published'
                    AND ps.shift_id IS NOT NULL
                    AND gs.tanggal::date <= CURRENT_DATE
                ),

                -- =================================================
                -- 3. GABUNGKAN KALENDER
                -- =================================================
                kalender AS (
                    SELECT employee_id, tanggal
                    FROM non_flexible_calendar

                    UNION

                    SELECT employee_id, tanggal
                    FROM flexible_calendar
                ),

                -- =================================================
                -- 4. KONTRAK KARYAWAN PER TANGGAL
                -- =================================================
                kontrak_harian AS (
                    SELECT
                        k.employee_id,
                        k.tanggal,
                        c.id AS contract_id,

                        CASE
                            WHEN c.id IS NULL THEN TRUE
                            ELSE FALSE
                        END AS is_non_aktif

                    FROM kalender k

                    LEFT JOIN LATERAL (
                        SELECT c.id
                        FROM hr_contract c
                        WHERE c.employee_id = k.employee_id
                        AND c.state IN ('open', 'close')
                        AND c.date_start <= k.tanggal
                        AND (
                            c.date_end IS NULL
                            OR c.date_end >= k.tanggal
                        )
                        ORDER BY c.date_start DESC, c.id DESC
                        LIMIT 1
                    ) c ON TRUE
                ),

                -- =================================================
                -- 5. SHIFT HARIAN
                -- Non-Flexible : hr_employee.shift_id
                -- Flexible     : planning_slot.shift_id
                -- =================================================
                shift_harian AS (
                    SELECT
                        k.employee_id,
                        k.tanggal,

                        CASE
                            WHEN COALESCE(rr.flexible_hours, FALSE) = TRUE
                                THEN ps.shift_id
                            ELSE e.shift_id
                        END AS shift_id

                    FROM kalender k

                    JOIN hr_employee e
                        ON e.id = k.employee_id

                    LEFT JOIN resource_resource rr
                        ON rr.id = e.resource_id

                    LEFT JOIN LATERAL (
                        SELECT ps.shift_id
                        FROM planning_slot ps
                        WHERE ps.employee_id = k.employee_id
                        AND ps.state = 'published'
                        AND ps.shift_id IS NOT NULL

                        AND ps.start_datetime <
                            (
                                (k.tanggal + INTERVAL '1 day')
                                AT TIME ZONE 'Asia/Jakarta'
                            )

                        AND ps.end_datetime >
                            (
                                k.tanggal::timestamp
                                AT TIME ZONE 'Asia/Jakarta'
                            )

                        ORDER BY ps.start_datetime
                        LIMIT 1

                    ) ps ON COALESCE(rr.flexible_hours, FALSE) = TRUE
                ),

                -- =================================================
                -- 6. ATTENDANCE PER HARI
                -- =================================================
                attendance_harian AS (
                    SELECT
                        att.employee_id,

                        (
                            att.check_in AT TIME ZONE 'UTC'
                            AT TIME ZONE 'Asia/Jakarta'
                        )::date AS tanggal,

                        MIN(att.check_in) AS actual_checkin,
                        MAX(att.check_out) AS actual_checkout,
                        
                        MIN(att.time_checkin) AS time_checkin,
				        MAX(att.time_checkout) AS time_checkout,
				
				        SUM(COALESCE(att.worked_hours, 0)) AS worked_hours,

                        SUM(
                            COALESCE(att.total_lembur_jam, 0)
                        ) AS total_lembur_jam,

                        SUM(
                            COALESCE(att.total_lembur_menit, 0)
                        ) AS total_lembur_menit
                        

                    FROM hr_attendance att
                    WHERE att.check_in IS NOT NULL

                    GROUP BY
                        att.employee_id,
                        (
                            att.check_in AT TIME ZONE 'UTC'
                            AT TIME ZONE 'Asia/Jakarta'
                        )::date
                ),

                -- =================================================
                -- 7. CUTI, IZIN, SAKIT
                -- Hanya leave yang sudah divalidasi
                -- =================================================
                leave_harian AS (
                    SELECT
                        k.employee_id,
                        k.tanggal,

                        CASE
                            WHEN wet.code = 'LEAVE110'
                                THEN 'sakit'

                            WHEN wet.code = 'LEAVE120'
                                THEN 'izin'

                            ELSE 'cuti'
                        END AS status_leave

                    FROM kalender k

                    JOIN hr_leave l
                        ON l.employee_id = k.employee_id
                    AND l.state = 'validate'

                    AND (
                            l.date_from AT TIME ZONE 'UTC'
                            AT TIME ZONE 'Asia/Jakarta'
                    )::date <= k.tanggal

                    AND (
                            l.date_to AT TIME ZONE 'UTC'
                            AT TIME ZONE 'Asia/Jakarta'
                    )::date >= k.tanggal

                    JOIN hr_leave_type lt
                        ON lt.id = l.holiday_status_id

                    LEFT JOIN hr_work_entry_type wet
                        ON wet.id = lt.work_entry_type_id
                ),

                -- =================================================
                -- 8. DATA DASAR
                -- =================================================
                data_dasar AS (
                    SELECT
                        k.employee_id,
                        k.tanggal,

                        e.department_id,

                        sh.shift_id,

                        ms.start_checkin,
                        ms.start_checkout,

                        ms.start_time,
                        ms.end_time,

                        a.actual_checkin,
                        a.actual_checkout,
                        a.time_checkin,
						a.time_checkout,
						a.worked_hours,

                        COALESCE(a.total_lembur_jam, 0)
                            AS total_lembur_jam,

                        COALESCE(a.total_lembur_menit, 0)
                            AS total_lembur_menit,

                        kh.is_non_aktif,

                        lh.status_leave,

                        EXTRACT(ISODOW FROM k.tanggal)::integer
                            AS hari

                    FROM kalender k

                    JOIN hr_employee e
                        ON e.id = k.employee_id

                    JOIN kontrak_harian kh
                        ON kh.employee_id = k.employee_id
                    AND kh.tanggal = k.tanggal

                    LEFT JOIN shift_harian sh
                        ON sh.employee_id = k.employee_id
                    AND sh.tanggal = k.tanggal

                    LEFT JOIN eran_master_shift ms
                        ON ms.id = sh.shift_id

                    LEFT JOIN attendance_harian a
                        ON a.employee_id = k.employee_id
                    AND a.tanggal = k.tanggal

                    LEFT JOIN leave_harian lh
                        ON lh.employee_id = k.employee_id
                    AND lh.tanggal = k.tanggal
                ),

                -- =================================================
                -- 9. STATUS ABSENSI
                -- =================================================
                status_harian AS (
                    SELECT
                        d.*,

                        CASE
                            WHEN d.hari = 7
                                THEN 'libur'

                            WHEN d.is_non_aktif = TRUE
                                THEN 'non_aktif'

                            WHEN d.status_leave IS NOT NULL
                                THEN d.status_leave

                            WHEN d.hari = 6 AND d.shift_id = 49
        						THEN 'libur'

                            WHEN d.actual_checkin IS NOT NULL
                                THEN 'hadir'

                            WHEN d.shift_id IS NOT NULL
                                THEN 'alfa'

                            ELSE 'libur'
                        END AS status_absen

                    FROM data_dasar d
                ),

                -- =================================================
                -- 10. HITUNG JADWAL DAN KETERLAMBATAN
                -- =================================================
                kalkulasi AS (
                    SELECT
                        s.*,

                        CASE
                            WHEN s.shift_id IS NOT NULL
                            THEN
                                s.tanggal::timestamp
                                + (
                                    COALESCE(s.start_checkin, 0)
                                    * INTERVAL '1 hour'
                                )
                        END AS jadwal_masuk_datetime,

                        CASE
                            WHEN s.shift_id IS NOT NULL
                            THEN
                                s.tanggal::timestamp
                                + (
                                    COALESCE(s.start_checkout, 0)
                                    * INTERVAL '1 hour'
                                )
                                + CASE
                                    WHEN s.end_time < s.start_time
                                    THEN INTERVAL '1 day'
                                    ELSE INTERVAL '0 day'
                                END
                        END AS jadwal_keluar_datetime

                    FROM status_harian s
                ),

                hasil AS (
                    SELECT
                        k.*,

                        CASE
                            WHEN k.status_absen = 'hadir'
                            AND NULLIF(TRIM(k.time_checkin), '') IS NOT NULL
                 			AND k.start_time IS NOT NULL

                            THEN GREATEST(
                                0,
                                EXTRACT(
                                    EPOCH FROM (
                                        k.time_checkin::time
				                        -
				                        (
				                            TIME '00:00:00'
				                            + (k.start_time * INTERVAL '1 hour')
				                        )
                                    )
                                ) / 60.0
                            )

                            ELSE 0
                        END AS terlambat_menit

                    FROM kalkulasi k
                )

                -- =================================================
                -- 11. HASIL AKHIR DAILY VIEW
                -- =================================================
                SELECT
                    (
                        h.employee_id::bigint * 1000000
                        + (h.tanggal - DATE '2000-01-01')::bigint
                    ) AS id,

                    h.employee_id,
                    e.department_id,
                    e.employee_type,

                    h.tanggal AS date,

                    h.shift_id,

                    CASE
                        WHEN h.hari BETWEEN 1 AND 5 THEN 'hkb'
                        WHEN h.hari = 6 THEN 'hks'
                        ELSE 'hkm'
                    END AS jenis_hari,

                    h.start_time AS jadwal_masuk,
                    h.end_time AS jadwal_keluar,

                    h.time_checkin as actual_checkin,
                    h.time_checkout as actual_checkout,

                    h.worked_hours AS total_jam_kerja,

                    ROUND(
                        h.terlambat_menit::numeric,
                        2
                    )::float AS terlambat_menit,

                    ROUND(
                        (h.terlambat_menit / 60.0)::numeric,
                        2
                    )::float AS terlambat_jam,

                    CASE
                        WHEN h.terlambat_menit >= 1 THEN 1
                        ELSE 0
                    END AS frekuensi_terlambat,

                    h.status_absen,

                    h.total_lembur_jam,
                    h.total_lembur_menit

                FROM hasil h

                JOIN hr_employee e
                    ON e.id = h.employee_id
    
            )
        """)
