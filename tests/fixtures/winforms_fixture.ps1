# A WinForms window for tests/background_matrix.py: classic Win32 controls driven by window messages.
Add-Type -AssemblyName System.Windows.Forms
$form = New-Object Windows.Forms.Form
$form.Text = 'ok-use WinForms fixture'
$form.Size = New-Object Drawing.Size(420, 420)
$form.StartPosition = 'Manual'
$form.Location = New-Object Drawing.Point(40, 40)

function Add-Labeled($label, $control, $y) {
    $l = New-Object Windows.Forms.Label
    $l.Text = $label; $l.Location = New-Object Drawing.Point(10, ($y + 3)); $l.Width = 90
    $control.Location = New-Object Drawing.Point(110, $y); $control.Width = 260
    $control.AccessibleName = $label
    $form.Controls.Add($l); $form.Controls.Add($control)
}

$name = New-Object Windows.Forms.TextBox
Add-Labeled 'Name' $name 10
$notes = New-Object Windows.Forms.TextBox
$notes.Multiline = $true; $notes.Height = 60
Add-Labeled 'Notes' $notes 40
$country = New-Object Windows.Forms.ComboBox
$country.DropDownStyle = 'DropDownList'
[void]$country.Items.AddRange(@('Japan', 'Norway', 'Norway extended'))
$country.SelectedIndex = 0
Add-Labeled 'Country' $country 110
$fruits = New-Object Windows.Forms.ListBox
[void]$fruits.Items.AddRange(@('Apple', 'Banana', 'Cherry'))
$fruits.Height = 60
Add-Labeled 'Fruits' $fruits 140
$check = New-Object Windows.Forms.CheckBox
$check.Text = 'Enabled'; $check.Location = New-Object Drawing.Point(110, 210)
$form.Controls.Add($check)
$count = New-Object Windows.Forms.Label
$count.Text = 'Submissions: 0'
$count.Location = New-Object Drawing.Point(220, 245); $count.Width = 150
$form.Controls.Add($count)
$script:submissions = 0
$button = New-Object Windows.Forms.Button
$button.Text = 'Submit test'; $button.Location = New-Object Drawing.Point(110, 240); $button.Width = 100
$button.Add_Click({ $script:submissions++; $count.Text = "Submissions: $script:submissions" })
$form.Controls.Add($button)

# A modal dialog owned by the form: it disables the form until OK, like an app's own prompt.
$result = New-Object Windows.Forms.Label
$result.Text = 'Dialog result: none'
$result.Location = New-Object Drawing.Point(220, 285); $result.Width = 180
$form.Controls.Add($result)
$open = New-Object Windows.Forms.Button
$open.Text = 'Open dialog'; $open.Location = New-Object Drawing.Point(110, 280); $open.Width = 100
$open.Add_Click({
    $dlg = New-Object Windows.Forms.Form
    $dlg.Text = 'ok-use WinForms dialog'
    $dlg.Size = New-Object Drawing.Size(300, 160)
    $dlg.StartPosition = 'Manual'
    $dlg.Location = New-Object Drawing.Point(90, 120)
    $dlg.ShowInTaskbar = $false
    $field = New-Object Windows.Forms.TextBox
    $field.AccessibleName = 'Dialog name'
    $field.Location = New-Object Drawing.Point(10, 10); $field.Width = 260
    $ok = New-Object Windows.Forms.Button
    $ok.Text = 'OK'; $ok.Location = New-Object Drawing.Point(10, 50)
    $ok.DialogResult = 'OK'
    $dlg.Controls.Add($field); $dlg.Controls.Add($ok); $dlg.AcceptButton = $ok
    if ($dlg.ShowDialog($form) -eq 'OK') { $result.Text = "Dialog result: $($field.Text)" }
    $dlg.Dispose()
})
$form.Controls.Add($open)

# Start without taking the foreground: the harness owns it.
$form.ShowInTaskbar = $true
[void]$form.ShowDialog()
