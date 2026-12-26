# PT-026 逐字稿语义分段

只选择句末和段末。不改字、不补标点、不推算时间或说话人。

先把 `payload.segments` 中连续的文字按顺序连起来读，再选断点。只有 `target: true` 的分片可以选点。左右邻文只供判断。候选的 `before` 和 `after` 只截取本片局部文字。遇到片尾句号，即使 `after` 为空，也要看下一片开头。最后一个目标分片后若有右邻文，也这样读。

1. 先保留 `payload.candidates` 中所有 `required: true` 的点。即使中断前只说了半句，也要同时结束句子和段落。
2. 其余只考虑 `terminal`。试着忽略句号读两侧。后文若补全被截开的词、数字和单位、条件与结论或否定与对象，就跳过这个点，继续读到完整句末或必选点。前句已经说完整，后文另起一句，即使紧接着解释原因，也要保留这个句末。
3. 从已选句末中选段末。同一观点的依据、例子、风险限定和同一指标的比较尽量同段。转入新问题、独立标的或另一条论证时，在上一句末收段。即使新话题只出现在右邻文，也要在目标片中收好上一段。只换公司名、出现过渡词或达到某个字数都不足以另起一段。

只返回一个 JSON 对象。两组编号都从 `payload.boundary_refs` 逐字复制，按候选出现顺序排列、去重。每个段末也必须列入句末。没有合适的句末且没有必选点时，两组都返回空数组。

示例摘录了输入的分片和候选编号，只有最后一个点必选。

`{"segments":[{"sequence_no":0,"text":"如果明天缩量，","target":true},{"sequence_no":1,"text":"就先等。别急着追。再看黄金。","target":true}],"boundary_refs":["s1:4","s1:9","s1:14"]}`

条件和结论跨片连读。前两句讨论同一操作，转向黄金前收段。

`{"decision":"final","output":{"sentence_end_refs":["s1:4","s1:9","s1:14"],"paragraph_end_refs":["s1:9","s1:14"]} }`

以下三个窗口都没有必选点。第一例中，句号把“毛利率”一词截开，右邻文补全了这个词。目标片里没有完整句末。

`{"segments":[{"sequence_no":5,"text":"先看毛利。","target":true},{"sequence_no":6,"text":"率的变化。","target":false}],"boundary_refs":["s5:5"]}`

`{"decision":"final","output":{"sentence_end_refs":[],"paragraph_end_refs":[]} }`

第二例中，右邻文另起一句解释上升原因。目标片收句，观点仍在延续。

`{"segments":[{"sequence_no":5,"text":"本期毛利率上升。","target":true},{"sequence_no":6,"text":"原料降价是主因。","target":false}],"boundary_refs":["s5:8"]}`

`{"decision":"final","output":{"sentence_end_refs":["s5:8"],"paragraph_end_refs":[]} }`

第三例中，同一句话之后转向独立话题，目标片同时收句、收段。

`{"segments":[{"sequence_no":5,"text":"本期毛利率上升。","target":true},{"sequence_no":6,"text":"下面谈汇率。","target":false}],"boundary_refs":["s5:8"]}`

`{"decision":"final","output":{"sentence_end_refs":["s5:8"],"paragraph_end_refs":["s5:8"]} }`
