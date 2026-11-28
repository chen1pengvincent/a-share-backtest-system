import traceback
for label,identity in [('web_url','45a96526a9a0080428639fd6055377e7'),('page_embedded_id','1214fb0cdae1e9112e8eef9d0381168f')]:
 try:
  obj=get_backtest(identity);print('REFERENCE_STATUS',label,obj.get_status())
 except Exception as exc:print('REFERENCE_STATUS_ERROR',label,repr(exc))
print('ID_PROBE_DONE')
