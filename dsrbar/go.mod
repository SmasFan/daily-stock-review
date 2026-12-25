module dsrbar

go 1.27.3

tool github.com/egoist/mygo/cmd/mygo

require github.com/egoist/mygo v0.11.1

require (
	github.com/ebitengine/purego v0.11.1 // indirect
	golang.org/x/net v0.59.0 // indirect
	golang.org/x/text v0.43.0 // indirect
)

// 本地补丁：popover 打开后 hold（applicationDefined）+ 外部点击 hide 而非销毁
replace github.com/egoist/mygo => /Users/smas/code/dsrbar-mygo
