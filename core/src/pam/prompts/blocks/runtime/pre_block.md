<!-- 执行前被代码拦下、没有执行的调用，返回给模型的说明（turn_tools.ToolExecutor.pre_block）。proactive_confirm 的 why 取 why.* 里的一句（或投递回合带来的原因）；
     shell_literal 的 lit 是命中的写法。 -->
<!-- proactive_confirm -->
这一轮是主动发消息，{{why}}：没有执行。先问他一句现在还要不要做（说清是哪件事、什么时候答应的），他说要再做；不要说已经做了，也不要换别的工具去做。
<!-- why.device -->
要在他的设备上跑命令 / 写文件
<!-- why.overwrite -->
会覆盖他已有的文件
<!-- why.unasked -->
他还没说要做，这一步会新建或改动他的文件 / 产物
<!-- shell_literal -->
没有写：content 里的 {{lit}} 是 shell 语法，file.write 不执行命令，会原样把这几个字符写进文件。要写命令的输出就用 exec.run 跑命令，比如 date > 路径，带同样的 device_id；确实就要写这几个字符，原样再调一次 file.write。
