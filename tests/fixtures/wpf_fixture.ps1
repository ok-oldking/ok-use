# A WPF window for tests/background_matrix.py: no per-control HWNDs, so actions go through MSAA.
Add-Type -AssemblyName PresentationFramework
[xml]$xaml = @'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        Title="ok-use WPF fixture" Width="440" Height="440" Left="80" Top="80" ShowActivated="False">
  <StackPanel Margin="10">
    <TextBox AutomationProperties.Name="Name" Margin="2"/>
    <TextBox AutomationProperties.Name="Notes" AcceptsReturn="True" Height="50" Margin="2"/>
    <ComboBox AutomationProperties.Name="Country" SelectedIndex="0" Margin="2">
      <ComboBoxItem>Japan</ComboBoxItem><ComboBoxItem>Norway</ComboBoxItem>
    </ComboBox>
    <ListBox AutomationProperties.Name="Fruits" Height="60" Margin="2">
      <ListBoxItem>Apple</ListBoxItem><ListBoxItem>Banana</ListBoxItem><ListBoxItem>Cherry</ListBoxItem>
    </ListBox>
    <CheckBox Content="Enabled" Margin="2"/>
    <TabControl Height="60" Margin="2">
      <TabItem Header="First"/><TabItem Header="Second"/>
    </TabControl>
    <StackPanel Orientation="Horizontal">
      <Button x:Name="Submit" Content="Submit test" Width="100" Margin="2"
              xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"/>
      <TextBlock x:Name="Count" Text="Submissions: 0" Margin="8,4"
                 xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"/>
    </StackPanel>
  </StackPanel>
</Window>
'@
$window = [Windows.Markup.XamlReader]::Load((New-Object System.Xml.XmlNodeReader $xaml))
$script:n = 0
$count = $window.FindName('Count')
$window.FindName('Submit').Add_Click({ $script:n++; $count.Text = "Submissions: $script:n" })
[void]$window.ShowDialog()
