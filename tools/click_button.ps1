param([string]$Name='Start consoles')
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$root=[System.Windows.Automation.AutomationElement]::RootElement
$cond=New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty,'Clash AI')
$w=$root.FindFirst([System.Windows.Automation.TreeScope]::Children,$cond)
if(-not $w){ 'window not found'; exit 1 }
$btn=$w.FindFirst([System.Windows.Automation.TreeScope]::Descendants,
  (New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty,$Name)))
if(-not $btn){ "button '$Name' not found"; exit 1 }
try {
  $p=$btn.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern); $p.Invoke(); 'invoke ok'
} catch {
  try { $btn.GetCurrentPattern([System.Windows.Automation.LegacyIAccessiblePattern]::Pattern).DoDefaultAction(); 'legacy ok' }
  catch { 'no pattern: '+$_.Exception.Message }
}
$r=$btn.Current.BoundingRectangle; "rect: $($r.X),$($r.Y) $($r.Width)x$($r.Height)"
