using System;
using System.IO;

class FakeSteamCmd
{
    static int Main(string[] args)
    {
        string dir = null;
        string beta = null;
        for (int i = 0; i < args.Length; i++)
        {
            if (args[i] == "+force_install_dir" && i + 1 < args.Length) dir = args[i + 1];
            if (args[i] == "-beta" && i + 1 < args.Length) beta = args[i + 1];
        }
        Console.WriteLine("Loading Steam API...OK");
        Console.WriteLine("Logging in user 'anonymous'...");
        if (dir == null && beta == null && args.Length == 1 && args[0] == "+quit")
        {
            // Bootstrap/self-update pass: this fake client is already current.
            Console.WriteLine("Checking for available updates...");
            Console.WriteLine("Verifying installation...");
            Console.WriteLine("Unloading Steam API...OK");
            return 0;
        }
        if (dir == null || beta != "default_old")
        {
            Console.WriteLine("ERROR! Invalid arguments: dir=" + dir + " beta=" + beta);
            return 1;
        }
        Console.WriteLine("Update state (0x61) downloading, progress: 12.50 (128 / 1024)");
        Console.WriteLine("Update state (0x61) downloading, progress: 55.00 (563 / 1024)");
        Console.WriteLine("Update state (0x61) downloading, progress: 100.00 (1024 / 1024)");
        Directory.CreateDirectory(dir);
        string data = Path.Combine(dir, "valheim_server_Data");
        Directory.CreateDirectory(Path.Combine(data, "Managed"));
        Directory.CreateDirectory(Path.Combine(data, "Plugins"));
        string here = AppDomain.CurrentDomain.BaseDirectory;
        File.Copy(Path.Combine(here, "fake_server.exe"), Path.Combine(dir, "valheim_server.exe"), true);
        File.WriteAllText(Path.Combine(data, "Managed", "Assembly-CSharp.dll"), "original-managed");
        File.WriteAllText(Path.Combine(data, "Plugins", "orig_plugin.txt"), "original-plugin");
        Console.WriteLine("Success! App '896660' fully installed.");
        return 0;
    }
}
