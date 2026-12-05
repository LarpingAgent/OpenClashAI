Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$root=[System.Windows.Automation.AutomationElement]::RootElement
$cond=New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::NameProperty,'Clash AI')
$w=$root.FindFirst([System.Windows.Automation.TreeScope]::Children,$cond)
if(-not $w){ 'window not found'; exit }
'TITLE: '+$w.Current.Name
$all=$w.FindAll([System.Windows.Automation.TreeScope]::Descendants,[System.Windows.Automation.Condition]::TrueCondition)
$n=0
foreach($e in $all){
  $t=$e.Current.Name
  if($t -and $n -lt 50){ ' - '+$t; $n++ }
}
