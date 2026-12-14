# SmartAttendance – بداية المشروع

نظام أولي لإدارة الفروع والموظفين وأجهزة البصمة واستقبال حركات الحضور.

## التشغيل محلياً
1. ثبتي Python 3.12.
2. افتحي الطرفية داخل مجلد المشروع.
3. نفذي:
   ```bash
   python -m venv .venv
   # Windows:
   .venv\Scripts\activate
   pip install -r requirements.txt
   uvicorn app.main:app --reload
   ```
4. افتحي `http://127.0.0.1:8000/docs` لتجربة واجهات API.

## النشر
- ارفعي الملفات إلى GitHub.
- في Render اختاري Web Service.
- Build Command: `pip install -r requirements.txt`
- Start Command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- أضيفي PostgreSQL وأنشئي متغير البيئة `DATABASE_URL` بقيمة رابط قاعدة البيانات.

## تنبيه مهم
هذا إصدار تأسيسي API وليس النظام النهائي ولا يتصل تلقائياً بأجهزة ZKTeco بعد.
يجب تحديد طريقة الاتصال المدعومة في كل موديل (Push/ADMS أو TCP/IP عبر برنامج وسيط داخل شبكة الفرع).
قبل التشغيل الفعلي يلزم إضافة تسجيل دخول وصلاحيات، سجل تدقيق للتعديلات، تقارير، واختبارات لمنع تكرار/ترتيب البصمات عند وصولها متأخرة.
